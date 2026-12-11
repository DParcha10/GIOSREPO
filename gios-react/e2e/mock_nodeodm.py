"""A stand-in NodeODM node for the browser tests.

It speaks the parts of NodeODM's HTTP API that Tiepoint uses (info, options,
the chunked init/upload/commit upload, task info/output, cancel/restart/remove and
download/all.zip), moves each task from queued to running to completed over a few
seconds, and hands back a small but real result: a georeferenced orthophoto, DSM
and DTM in UTM zone 14N (Austin, Texas), a LAZ header and a PDF.

It never runs OpenDroneMap and never touches the network, so the tests run offline.

    python mock_nodeodm.py --port 3901
"""
import argparse
import io
import json
import os
import struct
import tempfile
import threading
import time
import uuid as uuidlib
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import numpy as np
import rasterio
from rasterio.transform import from_origin

# 40 m x 40 m at 5 cm/px. The checkpoints in fixtures/gcp_list.txt fall inside it.
CRS = "EPSG:32614"
ORIGIN_X, ORIGIN_Y = 621000.0, 3349040.0
PIXEL = 0.05
SIZE = 800

QUEUE_SECONDS = 1.0
RUN_SECONDS = 4.0


def dsm_height(x, y):
    """Ground height used for the DSM: a gentle slope from 150 m to 154 m."""
    return 150.0 + (np.asarray(x) - ORIGIN_X) * 0.05 + (ORIGIN_Y - np.asarray(y)) * 0.05


def _build_outputs(workdir):
    profile = dict(driver="GTiff", width=SIZE, height=SIZE, crs=CRS,
                   transform=from_origin(ORIGIN_X, ORIGIN_Y, PIXEL, PIXEL))
    cols, rows = np.meshgrid(np.arange(SIZE), np.arange(SIZE))
    xs = ORIGIN_X + (cols + 0.5) * PIXEL
    ys = ORIGIN_Y - (rows + 0.5) * PIXEL

    # Orthophoto: a field with a road and white survey targets, so screenshots read as a map.
    rgb = np.zeros((3, SIZE, SIZE), dtype="uint8")
    rgb[0], rgb[1], rgb[2] = 96, 128, 72
    checker = ((cols // 40 + rows // 40) % 2).astype(bool)
    rgb[1][checker] = 140
    road = (np.abs(cols - rows) < 30)
    for band, val in zip(rgb, (150, 145, 135)):
        band[road] = val
    for tx, ty in ((621010.0, 3349030.0), (621030.0, 3349010.0), (621020.0, 3349020.0)):
        c, r = int((tx - ORIGIN_X) / PIXEL), int((ORIGIN_Y - ty) / PIXEL)
        rgb[:, r - 10:r + 10, c - 10:c + 10] = 255
    ortho = os.path.join(workdir, "odm_orthophoto.tif")
    with rasterio.open(ortho, "w", count=3, dtype="uint8", **profile) as dst:
        dst.write(rgb)

    dems = {}
    for name, bump in (("dsm", 0.0), ("dtm", -0.02)):
        path = os.path.join(workdir, f"{name}.tif")
        heights = (dsm_height(xs, ys) + bump).astype("float32")[None, :, :]
        with rasterio.open(path, "w", count=1, dtype="float32", nodata=-9999.0, **profile) as dst:
            dst.write(heights)
        dems[name] = path

    head = bytearray(375)
    head[0:4] = b"LASF"
    head[24], head[25] = 1, 2
    struct.pack_into("<I", head, 107, 48213)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.write(ortho, "odm_orthophoto/odm_orthophoto.tif")
        zf.write(dems["dsm"], "odm_dem/dsm.tif")
        zf.write(dems["dtm"], "odm_dem/dtm.tif")
        zf.writestr("odm_georeferencing/odm_georeferenced_model.laz", bytes(head))
        zf.writestr("odm_report/report.pdf", b"%PDF-1.4\n% mock ODM quality report\n%%EOF\n")
    return buf.getvalue()


class Node:
    def __init__(self, zip_bytes, token=""):
        self.zip_bytes = zip_bytes
        self.token = token
        self.tasks = {}
        self.lock = threading.Lock()

    def state(self, uuid):
        t = self.tasks[uuid]
        if t["cancelled"]:
            return 50, 0.0  # CANCELED
        if t["committed_at"] is None:
            return 10, 0.0  # QUEUED
        age = time.time() - t["committed_at"]
        if age < QUEUE_SECONDS:
            return 10, 0.0
        if age < QUEUE_SECONDS + RUN_SECONDS:
            return 20, round(100.0 * (age - QUEUE_SECONDS) / RUN_SECONDS, 1)  # RUNNING
        return 40, 100.0  # COMPLETED


def make_handler(node):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # keep the test output quiet
            pass

        def _send(self, status, body, ctype="application/json"):
            data = json.dumps(body).encode() if ctype == "application/json" else body
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorised(self, query):
            if node.token and query.get("token", [""])[0] != node.token:
                self._send(403, {"error": "Invalid authentication token"})
                return False
            return True

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(length) if length else b""

        def do_GET(self):
            url = urlparse(self.path)
            query = parse_qs(url.query)
            if not self._authorised(query):
                return
            parts = url.path.strip("/").split("/")
            if url.path == "/info":
                return self._send(200, {"version": "2.5.0", "engine": "odm", "engineVersion": "3.5.6",
                                        "taskQueueCount": 0, "maxImages": None, "cpuCores": 8,
                                        "maxParallelTasks": 2})
            if url.path == "/options":
                names = ["dsm", "dtm", "cog", "orthophoto-resolution", "feature-quality", "dem-resolution"]
                return self._send(200, [{"name": n, "type": "string", "value": ""} for n in names])
            if len(parts) == 3 and parts[0] == "task" and parts[2] == "info":
                uuid = parts[1]
                if uuid not in node.tasks:
                    return self._send(200, {"error": f"{uuid} not found"})
                code, progress = node.state(uuid)
                t = node.tasks[uuid]
                return self._send(200, {"uuid": uuid, "name": t["name"], "status": {"code": code},
                                        "progress": progress, "processingTime": int(progress * 40),
                                        "imagesCount": len(t["images"]), "options": []})
            if len(parts) == 3 and parts[0] == "task" and parts[2] == "output":
                return self._send(200, ["[INFO] Mock NodeODM: running opensfm", "[INFO] Georeferencing with GCPs"])
            if len(parts) == 4 and parts[0] == "task" and parts[2] == "download":
                if parts[1] not in node.tasks or node.state(parts[1])[0] != 40:
                    return self._send(200, {"error": "Task is not completed"})
                return self._send(200, node.zip_bytes, ctype="application/zip")
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            url = urlparse(self.path)
            query = parse_qs(url.query)
            if not self._authorised(query):
                return
            body = self._body()
            if url.path == "/task/new/init":
                uuid = str(uuidlib.uuid4())
                name = "Task"
                marker = b'name="name"\r\n\r\n'
                if marker in body:
                    name = body.split(marker, 1)[1].split(b"\r\n", 1)[0].decode(errors="replace")
                with node.lock:
                    node.tasks[uuid] = {"name": name, "images": [], "committed_at": None, "cancelled": False}
                return self._send(200, {"uuid": uuid})
            if url.path.startswith("/task/new/upload/"):
                uuid = url.path.rsplit("/", 1)[1]
                filename = body.split(b'filename="', 1)[1].split(b'"', 1)[0].decode() if b'filename="' in body else "?"
                node.tasks[uuid]["images"].append(filename)
                return self._send(200, {"success": True})
            if url.path.startswith("/task/new/commit/"):
                uuid = url.path.rsplit("/", 1)[1]
                node.tasks[uuid]["committed_at"] = time.time()
                return self._send(200, {"uuid": uuid})
            if url.path in ("/task/cancel", "/task/restart", "/task/remove"):
                uuid = parse_qs(body.decode(errors="replace")).get("uuid", [""])[0]
                if uuid in node.tasks:
                    if url.path == "/task/cancel":
                        node.tasks[uuid]["cancelled"] = True
                    elif url.path == "/task/restart":
                        node.tasks[uuid].update(cancelled=False, committed_at=time.time())
                return self._send(200, {"success": True})
            return self._send(404, {"error": "not found"})

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=3901)
    parser.add_argument("--token", default=os.environ.get("MOCK_NODEODM_TOKEN", ""))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="mock-nodeodm-") as workdir:
        node = Node(_build_outputs(workdir), token=args.token)
        server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(node))
        print(f"Mock NodeODM listening on http://127.0.0.1:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
