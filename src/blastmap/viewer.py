import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files


def render(report):
    assets = files("blastmap").joinpath("web")
    template = assets.joinpath("index.html").read_text(encoding="utf-8")
    payload = json.dumps(report, ensure_ascii=True).replace("<", r"\u003c")
    style = assets.joinpath("style.css").read_text(encoding="utf-8")
    script = assets.joinpath("app.js").read_text(encoding="utf-8")
    return (
        template.replace("/* STYLE */", style)
        .replace("/* SCRIPT */", script)
        .replace("<!-- DATA -->", payload)
    )


def serve(document, port):
    body = document.encode("utf-8")

    class Viewer(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", port), Viewer) as server:
        print(f"BlastMap viewer http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
