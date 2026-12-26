"""Serve a generated search index and its PDF pages on this computer only."""

import argparse
from functools import lru_cache
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import shutil
import socket
from threading import Lock
from urllib.parse import quote, urlsplit
from urllib.request import url2pathname


PROJECT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 18765
INDEX_DATA = re.compile(r'(<script id="index" type="application/json">)(.*?)(</script>)', re.S)
RESOURCE = re.compile(r"/(preview|image|pdf)/([0-9]{1,8})(?:/([0-9]{1,8}))?(?:\.pdf)?")
RENDER_LOCK = Lock()


def load_index(index_path):
    html = index_path.read_text(encoding="utf-8")
    match = INDEX_DATA.search(html)
    if match is None:
        raise ValueError("没有找到全文索引。请先运行 build_index.py 生成搜索页。")
    data = json.loads(match.group(2))
    files = []
    for number, doc in enumerate(data["documents"]):
        url = urlsplit(doc.pop("url"))
        file = Path(url2pathname(url.path))
        if url.scheme != "file" or url.netloc or not file.is_absolute() or file.suffix.lower() != ".pdf":
            raise ValueError("索引中包含无法识别的本机 PDF 路径。")
        files.append((file, doc["title"], len(doc["pages"])))
        doc["preview"] = f"/preview/{number}/"
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    page = html[:match.start(2)] + payload + html[match.end(2):]
    return page.encode("utf-8"), files


@lru_cache(maxsize=12)
def render_page(file, page_number, modified_ns):
    import pypdfium2
    from io import BytesIO

    with RENDER_LOCK, pypdfium2.PdfDocument(file) as pdf:
        page = pdf[page_number - 1]
        try:
            scale = min(2.2, 1500 / max(page.get_size()))
            bitmap = page.render(scale=scale)
            try:
                with BytesIO() as out:
                    bitmap.to_pil().save(out, format="PNG")
                    return out.getvalue()
            finally:
                bitmap.close()
        finally:
            page.close()


def preview(number, page, count, title, file):
    original = f"/pdf/{number}.pdf#page={page}"
    previous = f'<a href="/preview/{number}/{page - 1}">上一页</a>' if page > 1 else ""
    next_page = f'<a href="/preview/{number}/{page + 1}">下一页</a>' if page < count else ""
    return f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{escape(title)} · 第 {page} 页</title>
<style>
  body{{margin:0;background:#f1f5f2;color:#172e2c;font:16px/1.5 system-ui,sans-serif}}
  header{{position:sticky;top:0;padding:10px 22px;background:#fff;border-bottom:1px solid #cddad4}}
  nav{{display:flex;align-items:center;flex-wrap:wrap;gap:8px 18px}}
  a{{color:#0b5d50;text-underline-offset:3px}}
  h1{{font-size:16px;margin:6px 0 0;overflow-wrap:anywhere}}
  main{{padding:16px}} img{{display:block;max-width:100%;height:auto;margin:auto;background:#fff}}
</style>
<header>
  <nav aria-label="PDF 导航"><a href="/">返回搜索</a>{previous}
    <span>第 {page} / {count} 页</span>{next_page}
    <a href="{original}" target="_blank" rel="noopener">打开原始 PDF</a>
    <a href="/pdf/{number}.pdf" download="{escape(file.name, quote=True)}">保存 PDF</a>
  </nav>
  <h1>{escape(title)}</h1>
</header>
<main><img src="/image/{number}/{page}" alt="PDF 第 {page} 页"></main>
</html>""".encode("utf-8")


class IndexServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class SearchHandler(BaseHTTPRequestHandler):
    server_version = "LocalPDFSearch"

    def do_GET(self):
        self.respond()

    def do_HEAD(self):
        self.respond()

    def respond(self):
        if self.headers.get("Host", "").lower() != f"{HOST}:{self.server.server_port}":
            self.send_error(403)
            return
        path = urlsplit(self.path).path
        if path == "/":
            self.send_bytes(self.server.html, "text/html; charset=utf-8")
            return
        if path == "/health":
            self.send_bytes(b"local-pdf-search\n", "text/plain; charset=utf-8")
            return
        match = RESOURCE.fullmatch(path)
        if match is None or int(match[2]) >= len(self.server.files):
            self.send_error(404)
            return
        action, number, page = match[1], int(match[2]), int(match[3] or 1)
        file, title, count = self.server.files[number]
        if not file.is_file() or not 1 <= page <= count:
            self.send_error(404)
        elif action == "preview":
            self.send_bytes(preview(number, page, count, title, file), "text/html; charset=utf-8")
        elif action == "image":
            try:
                data = render_page(file, page, file.stat().st_mtime_ns)
            except Exception:
                self.send_error(422, "Cannot render this PDF page")
                return
            self.send_bytes(data, "image/png")
        else:
            with file.open("rb") as stream:
                filename = quote(file.name, safe="")
                self.send_headers("application/pdf", file.stat().st_size, [("Content-Disposition", "inline; filename*=UTF-8''" + filename)])
                if self.command == "GET":
                    shutil.copyfileobj(stream, self.wfile)

    def send_headers(self, mime, size, extra=()):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()

    def send_bytes(self, data, mime):
        self.send_headers(mime, len(data))
        if self.command == "GET":
            self.wfile.write(data)


def main():
    parser = argparse.ArgumentParser(description="为小绿鲸启动仅本机可访问的 PDF 全文搜索。")
    parser.add_argument("--index", type=Path, default=PROJECT / "output" / "search-index.html")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    try:
        import pypdfium2
        from PIL import Image
    except ImportError as error:
        raise SystemExit("请先安装 requirements.txt 中的依赖。") from error
    try:
        page, files = load_index(args.index)
        with IndexServer((HOST, args.port), SearchHandler) as server:
            server.html, server.files = page, files
            print(f"本地全文搜索已启动。http://{HOST}:{server.server_port}/", flush=True)
            server.serve_forever()
    except (ValueError, OSError) as error:
        raise SystemExit(str(error)) from error
    except KeyboardInterrupt:
        print("\n本地全文搜索已停止。")


if __name__ == "__main__":
    main()
