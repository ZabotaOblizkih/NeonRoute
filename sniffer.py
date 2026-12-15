import http.server, urllib.request, json, datetime

TARGET_PORT = 56839  # замените на актуальный порт llama-server.exe
LISTEN_PORT = 11435

class Proxy(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        if "/chat/completions" in self.path:
            ts = datetime.datetime.now().strftime("%H%M%S")
            fname = f"bionic_prompt_{ts}.json"
            try:
                parsed = json.loads(body.decode("utf-8"))
                with open(fname, "w", encoding="utf-8") as f:
                    json.dump(parsed, f, ensure_ascii=False, indent=2)
                msgs = parsed.get("messages", [])
                tools = parsed.get("tools", [])
                print(f"\n[+] Сохранен {fname} | messages: {len(msgs)} | tools: {len(tools)}")
            except Exception as e:
                print("Ошибка парсинга:", e)

        req = urllib.request.Request(
            f"http://127.0.0.1:{TARGET_PORT}{self.path}",
            data=body,
            headers={k: v for k, v in self.headers.items() if k.lower() != "host"},
            method="POST"
        )
        with urllib.request.urlopen(req) as resp:
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in ("transfer-encoding", "connection"):
                    self.send_header(k, v)
            self.end_headers()
            while chunk := resp.read(1024):
                self.wfile.write(chunk)
                self.wfile.flush()

    def do_GET(self):
        req = urllib.request.Request(f"http://127.0.0.1:{TARGET_PORT}{self.path}", method="GET")
        with urllib.request.urlopen(req) as resp:
            self.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in ("transfer-encoding", "connection"):
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(resp.read())

print(f"Прокси слушает 127.0.0.1:{LISTEN_PORT} -> 127.0.0.1:{TARGET_PORT}")
http.server.ThreadingHTTPServer(("127.0.0.1", LISTEN_PORT), Proxy).serve_forever()
