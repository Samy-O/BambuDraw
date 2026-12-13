"""LAN connection to a Bambu Lab printer: FTPS upload to the SD card and MQTT control.

The printer must be in LAN Only Mode with Developer Mode on. User 'bblp', password = LAN access code.
Callbacks run on network threads: the GUI must hand them over to its own thread.
"""
import ftplib
import hashlib
import io
import json
import ssl
import threading
import zipfile

import paho.mqtt.client as mqtt

MQTT_PORT = 8883
FTP_PORT = 990


def _insecure_context():
    # The printer uses a self-signed certificate, so it cannot be verified.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class ImplicitFTPS(ftplib.FTP_TLS):
    """FTP over implicit TLS (port 990), reusing the TLS session on the data channel as the printer requires."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._sock = None

    @property
    def sock(self):
        return self._sock

    @sock.setter
    def sock(self, value):
        if value is not None and not isinstance(value, ssl.SSLSocket):
            value = self.context.wrap_socket(value, server_hostname=self.host)
        self._sock = value

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session)
        return conn, size

    def storbinary(self, cmd, fp, blocksize=32768, callback=None, rest=None):
        # Same as ftplib's, minus conn.unwrap(): the printer never answers the TLS close and unwrap() hangs.
        self.voidcmd("TYPE I")
        with self.transfercmd(cmd, rest) as conn:
            while buf := fp.read(blocksize):
                conn.sendall(buf)
                if callback:
                    callback(buf)
        return self.voidresp()


def slice_info(seconds):
    """Metadata/slice_info.config: where the printer reads the time estimate it shows before starting."""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<config>\n'
            '  <header>\n    <header_item key="X-BBL-Client-Type" value="slicer"/>\n'
            '    <header_item key="X-BBL-Client-Version" value="01.10.00.00"/>\n  </header>\n'
            '  <plate>\n    <metadata key="index" value="1"/>\n'
            f'    <metadata key="prediction" value="{int(round(seconds or 0))}"/>\n'
            '    <metadata key="weight" value="0.00"/>\n    <metadata key="outside" value="false"/>\n'
            '    <metadata key="support_used" value="false"/>\n    <metadata key="label_object_enabled" value="false"/>\n'
            '  </plate>\n</config>\n')


def make_3mf(gcode_bytes, thumbnail=None, seconds=None):
    """A minimal .gcode.3mf holding the G-code as plate 1, for the project_file start method.
    thumbnail: PNG bytes shown on the printer's screen; seconds: the estimate shown with it."""
    md5 = hashlib.md5(gcode_bytes).hexdigest()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8"?>\n'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
                   '<Default Extension="gcode" ContentType="text/x.gcode"/></Types>')
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8"?>\n'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Target="/3D/3dmodel.model" Id="rel-1" '
                   'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
        z.writestr("3D/3dmodel.model",
                   '<?xml version="1.0" encoding="UTF-8"?>\n'
                   '<model unit="millimeter" xml:lang="en-US" '
                   'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
                   '<resources/><build/></model>')
        z.writestr("Metadata/plate_1.gcode", gcode_bytes)
        z.writestr("Metadata/plate_1.gcode.md5", md5)
        z.writestr("Metadata/slice_info.config", slice_info(seconds))
        if thumbnail:
            for name in ("plate_1.png", "plate_1_small.png", "top_1.png"):
                z.writestr("Metadata/" + name, thumbnail)
    return buf.getvalue(), md5


class Printer:
    def __init__(self, ip, serial, access_code, on_status=None, on_log=None):
        self.ip, self.serial, self.code = ip.strip(), serial.strip(), access_code.strip()
        self.on_status = on_status or (lambda state: None)
        self.on_log = on_log or (lambda msg: None)
        self.state = {}
        self.connected = False
        self._seq = 0
        self.error = None  # set when the printer refuses the connection
        self._closing = False
        self._lock = threading.Lock()
        self._client = None

    # ---------- MQTT ----------
    def connect(self):
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"bambu-plotter-{id(self) & 0xffff:x}")
        c.username_pw_set("bblp", self.code)
        c.tls_set_context(_insecure_context())
        c.tls_insecure_set(True)
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_message = self._on_message
        c.reconnect_delay_set(1, 30)
        self._client = c
        self.on_log(f"Connecting to {self.ip}…")
        c.connect_async(self.ip, MQTT_PORT, keepalive=30)
        c.loop_start()

    def disconnect(self):
        self._closing = True
        if self._client:
            self._client.disconnect()
            self._client.loop_stop()
            self._client = None
        self.connected = False

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            # A wrong access code will not fix itself: stop retrying and say so once.
            self.error = (f"Connection refused ({reason_code}). Check the access code, and that LAN Only Mode "
                          "and Developer Mode are on.")
            self.on_log(self.error)
            self._closing = True
            client.disconnect()
            self.on_status(dict(self.state))
            return
        self.connected = True
        self.error = None
        self.on_log("Connected.")
        client.subscribe(f"device/{self.serial}/report")
        self.request_status()
        self.on_status(dict(self.state))

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        was = self.connected
        self.connected = False
        if was and not self._closing:
            self.on_log(f"Connection lost ({reason_code}). Reconnecting…")
        self.on_status(dict(self.state))

    def _on_message(self, client, userdata, msg):
        try:
            data = json.loads(msg.payload)
        except ValueError:
            return
        p = data.get("print")
        if not isinstance(p, dict):
            return
        if p.get("command") in ("gcode_file", "project_file", "gcode_line") and p.get("result"):
            if str(p.get("result")).lower() == "success":
                self.on_log(f"Printer: {p.get('command')} accepted.")
            else:  # the reason is often just "error string": show the whole reply to see what it objects to
                self.on_log(f"Printer refused {p.get('command')}: {json.dumps(p)}")
        self.state.update({k: v for k, v in p.items() if k != "command"})
        self.on_status(dict(self.state))

    def _publish(self, payload):
        if not self._client or not self.connected:
            raise RuntimeError("Not connected to the printer.")
        with self._lock:
            self._seq += 1
            seq = str(self._seq)
        for section in payload.values():
            section["sequence_id"] = seq
        # No wait_for_publish(): this also runs inside MQTT callbacks, where waiting would block the network loop.
        info = self._client.publish(f"device/{self.serial}/request", json.dumps(payload))
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"Could not send the command ({mqtt.error_string(info.rc)}).")

    def request_status(self):
        self._publish({"pushing": {"command": "pushall", "version": 1, "push_target": 1}})

    def gcode_line(self, text):
        self._publish({"print": {"command": "gcode_line", "param": text.rstrip("\n") + "\n"}})

    def pause(self):
        self._publish({"print": {"command": "pause"}})

    def resume(self):
        self._publish({"print": {"command": "resume"}})

    def stop(self):
        self._publish({"print": {"command": "stop"}})

    # ---------- Upload and start ----------
    def upload(self, data, name, progress=None):
        """Write data to the SD card root as name. progress(sent_bytes, total_bytes)."""
        total, sent = len(data), 0

        def tick(buf):
            nonlocal sent
            sent += len(buf)
            if progress:
                progress(sent, total)

        ftp = ImplicitFTPS(context=_insecure_context(), timeout=30)
        try:
            ftp.connect(self.ip, FTP_PORT)
            ftp.login("bblp", self.code)
            ftp.prot_p()
            ftp.storbinary(f"STOR {name}", io.BytesIO(data), callback=tick)
        finally:
            try:
                ftp.close()
            except OSError:
                pass

    def send_and_start(self, gcode_text, name="bambu-plotter", method="gcode_file", sd_prefix="/sdcard/",
                       progress=None, thumbnail=None, seconds=None):
        """Upload the G-code and start it. method: 'gcode_file' (plain .gcode) or 'project_file' (.gcode.3mf,
        which can also carry a thumbnail and a time estimate for the printer's screen)."""
        gcode = gcode_text.encode("utf-8")
        if method == "project_file":
            data, md5 = make_3mf(gcode, thumbnail, seconds)
            fname = f"{name}.gcode.3mf"
            self.on_log(f"Uploading {fname} ({len(data) / 1024:.0f} KB)…")
            self.upload(data, fname, progress)
            self.on_log("Starting…")
            self._publish({"print": {
                "command": "project_file", "param": "Metadata/plate_1.gcode",
                "url": f"file://{sd_prefix}{fname}", "file": fname, "md5": md5,
                "subtask_name": name, "project_id": "0", "profile_id": "0", "task_id": "0", "subtask_id": "0",
                "bed_type": "auto", "timelapse": False, "bed_leveling": False, "bed_levelling": False,
                "flow_cali": False, "vibration_cali": False, "layer_inspect": False,
                "use_ams": False, "ams_mapping": "",
            }})
        else:
            fname = f"{name}.gcode"
            self.on_log(f"Uploading {fname} ({len(gcode) / 1024:.0f} KB)…")
            self.upload(gcode, fname, progress)
            self.on_log("Starting…")
            self._publish({"print": {"command": "gcode_file", "param": f"{sd_prefix}{fname}"}})
