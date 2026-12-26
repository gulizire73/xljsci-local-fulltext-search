"""Build an offline, page-level search index for a directory of PDFs."""

import argparse
import json
import logging
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
import unicodedata
import webbrowser

from pypdf import PdfReader


PROJECT = Path(__file__).resolve().parent
DEFAULT_OUTPUT = PROJECT / "output" / "search-index.html"
CJK = r"\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff"
NORMALIZED_CHARS = str.maketrans(
    {"\u00ad": "", "\u200b": "", "\u2010": "-", "\u2011": "-", "\u2212": "-"}
)


def normalize(text):
    text = unicodedata.normalize("NFKC", text).translate(NORMALIZED_CHARS)
    text = re.sub(r"(?<=\w)-[ \t]*\r?\n[ \t]*(?=\w)", "-", text)
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(rf"(?<=[{CJK}]) +(?=[{CJK}])", "", text)


def choose_directory():
    try:
        import tkinter
        from tkinter import filedialog
    except ImportError as error:
        raise SystemExit("无法打开文件夹选择窗口，请在命令行指定 PDF 文件夹。") from error
    try:
        window = tkinter.Tk()
    except tkinter.TclError as error:
        raise SystemExit("无法打开文件夹选择窗口，请在命令行指定 PDF 文件夹。") from error
    try:
        return filedialog.askdirectory(title="选择要搜索的 PDF 文件夹", parent=window)
    finally:
        window.destroy()


def extract_pdf(path, relative):
    with path.open("rb") as stream:
        pdf = PdfReader(stream)
        title = normalize(pdf.metadata.title or "") if pdf.metadata else ""
        pages = []
        for page_number, page in enumerate(pdf.pages, 1):
            try:
                pages.append(normalize(page.extract_text() or ""))
            except Exception as error:
                print(f"跳过页面 {relative} 第 {page_number} 页（{type(error).__name__}）", file=sys.stderr)
                pages.append("")
    return {"id": relative.as_posix(), "title": title or path.stem, "url": path.as_uri(), "pages": pages}


def write_html(payload, destination):
    template = (PROJECT / "search.html").read_text(encoding="utf-8")
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", suffix=".tmp", dir=destination.parent, encoding="utf-8", delete=False
    ) as file:
        temporary = Path(file.name)
        try:
            file.write(template.replace("<!--INDEX_DATA-->", serialized, 1))
            file.close()
            temporary.replace(destination)
        finally:
            if not file.closed:
                file.close()
            temporary.unlink(missing_ok=True)


def build_index(source, destination):
    documents = []
    folders = {".": []}
    skipped = 0
    paths = []
    for directory, _, names in os.walk(source):
        paths.extend(Path(directory) / name for name in names if Path(name).suffix.lower() == ".pdf")
    for number, path in enumerate(sorted(paths), 1):
        relative = path.relative_to(source)
        print(f"[{number}/{len(paths)}] {relative}", flush=True)
        try:
            document = extract_pdf(path, relative)
        except Exception as error:
            print(f"无法读取 {relative}（{type(error).__name__}）", file=sys.stderr)
            skipped += 1
            continue
        documents.append(document)
        folders.setdefault(relative.parent.as_posix(), []).append(document["id"])
        for parent in relative.parents:
            folders.setdefault(parent.as_posix(), [])
    if not documents:
        raise SystemExit("所选文件夹下没有成功读取的 PDF。")
    folders = {name: folders[name] for name in sorted(folders, key=lambda name: (name != ".", name.casefold()))}
    page_count = sum(len(document["pages"]) for document in documents)
    empty = sum(not text for document in documents for text in document["pages"])
    write_html({
        "documents": documents,
        "folders": folders,
        "pageCount": page_count,
        "emptyCount": empty,
        "skippedCount": skipped,
    }, destination)
    print(f"已生成 {destination}\n{len(documents)} 份 PDF，{page_count - empty} 页可搜索。")
    if empty or skipped:
        print(f"{empty} 页未提取到文字，{skipped} 份 PDF 无法读取。")


def main():
    parser = argparse.ArgumentParser(description="为文件夹中的 PDF 生成离线全文搜索页。")
    parser.add_argument("folder", nargs="?", help="包含 PDF 的文件夹，省略时打开文件夹选择窗口")
    parser.add_argument("-o", "--output", type=Path, default=DEFAULT_OUTPUT, help="生成的 HTML 文件路径")
    parser.add_argument("--open", action="store_true", help="生成后在默认浏览器打开")
    args = parser.parse_args()
    selection = args.folder or choose_directory()
    if not selection:
        return
    source = Path(selection).expanduser().resolve()
    destination = args.output.expanduser().resolve()
    if not source.is_dir():
        parser.error("请选择一个存在的 PDF 文件夹。")
    if destination.suffix.lower() != ".html" or destination == PROJECT / "search.html":
        parser.error("请选择一个 .html 输出文件，例如 output/search-index.html。")
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    build_index(source, destination)
    if args.open or args.folder is None:
        webbrowser.open(destination.as_uri())


if __name__ == "__main__":
    main()
