"""Files the neko browser downloads, as MCP tools.

Chromium saves every download to DOWNLOADS_DIR (DownloadDirectory policy). This
server shares that volume and lets any MCP client list, read and delete the
files, so agents without a shell on the host can use them too.
"""

import base64
import io
import mimetypes
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from markitdown import MarkItDown
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import (
    BlobResourceContents,
    EmbeddedResource,
    ImageContent,
    TextContent,
    ToolAnnotations,
)
from PIL import Image

DOWNLOADS_DIR = Path(os.environ.get("DOWNLOADS_DIR", "/downloads"))
PORT = int(os.environ.get("PORT", "8000"))
# Hosts mcpx uses to reach this server, comma separated (host:port).
ALLOWED_HOSTS = [h for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h]

# Large results are held in memory by mcpx and by clients, and the Claude API
# rejects images over 5 MB, so binaries above this are reported, not inlined.
MAX_INLINE_BYTES = 5 * 1024 * 1024
# Images go to the model: base64 must stay under the API's 5 MB image limit,
# and a long edge over 2000 px only costs tokens.
MAX_IMAGE_BYTES = 3_750_000
MAX_IMAGE_EDGE = 2000
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
SNIFF = [
    (b"%PDF-", "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF8", "image/gif"),
    (b"PK\x03\x04", "application/zip"),
]

# The slim base image ships no mime.types, so Office formats need naming here.
for ext, mime in {
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xls": "application/vnd.ms-excel",
    ".csv": "text/csv",
    ".ofx": "application/x-ofx",
    ".qfx": "application/x-qfx",
}.items():
    mimetypes.add_type(mime, ext)

mcp = FastMCP(
    "downloads",
    host="0.0.0.0",
    port=PORT,
    stateless_http=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=bool(ALLOWED_HOSTS),
        allowed_hosts=ALLOWED_HOSTS,
        allowed_origins=[],
    ),
)
markitdown = MarkItDown()


def _path(name: str) -> Path:
    """Resolves a name from downloads_list to a file directly in DOWNLOADS_DIR."""
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\0" in name:
        raise ValueError(f"not a download name: {name!r}")
    path = DOWNLOADS_DIR / name
    if not path.is_file():
        raise ValueError(f"no such download: {name!r}; call downloads_list")
    return path


def _mime(path: Path) -> str:
    with path.open("rb") as f:
        head = f.read(16)
    for magic, mime in SNIFF:
        if head.startswith(magic):
            if mime == "application/zip":
                # xlsx, docx and pptx are zip files; trust the extension for them.
                return mimetypes.guess_type(path.name)[0] or mime
            return mime
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def _visible(path: Path) -> bool:
    # Hidden files and Chromium's in-progress .crdownload files are not downloads yet.
    return path.is_file() and not path.name.startswith(".") and path.suffix != ".crdownload"


def _image(path: Path) -> ImageContent:
    data = path.read_bytes()
    mime = _mime(path)
    img = Image.open(io.BytesIO(data))
    if len(data) > MAX_IMAGE_BYTES or max(img.size) > MAX_IMAGE_EDGE or mime not in IMAGE_TYPES:
        img = img.convert("RGB")
        img.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE))
        quality = 85
        while True:
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=quality)
            if buf.tell() <= MAX_IMAGE_BYTES or min(img.size) < 200:
                break
            img = img.resize((img.width * 3 // 4, img.height * 3 // 4))
            quality = max(60, quality - 10)
        data, mime = buf.getvalue(), "image/jpeg"
    return ImageContent(type="image", data=base64.b64encode(data).decode(), mimeType=mime)


def _text(path: Path, mime: str) -> str:
    if mime in ("text/html", "application/xhtml+xml"):
        pass  # markitdown turns pages into markdown without script and style noise
    elif mime.startswith("text/") or mime in ("application/json", "application/xml"):
        return path.read_text(encoding="utf-8", errors="replace")
    try:
        text = markitdown.convert(str(path)).text_content or ""
        error = ""
    except Exception as e:  # unsupported or damaged file
        text, error = "", type(e).__name__
    if not text.strip():
        # A mislabelled text file, such as an error page saved as "statement.pdf".
        with path.open("rb") as f:
            head = f.read(4096)
        if b"\0" not in head:
            return path.read_text(encoding="utf-8", errors="replace")
        return f"(no text extracted{': ' + error if error else ''})"
    return text


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True), structured_output=False)
def downloads_list() -> str:
    """Lists the files the browser has downloaded, newest first.

    Downloads started in the playwright-personal browser land here. After
    browser_navigate reports "Download is starting", the file is still saved;
    call this to find it. Files still downloading are counted, not listed.
    """
    files = sorted(
        (p for p in DOWNLOADS_DIR.iterdir() if _visible(p)),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    partial = sum(1 for p in DOWNLOADS_DIR.iterdir() if p.suffix == ".crdownload")
    lines = ["name\tbytes\tmodified (UTC)\ttype"]
    for p in files:
        st = p.stat()
        modified = datetime.fromtimestamp(st.st_mtime, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        lines.append(f"{p.name}\t{st.st_size}\t{modified}\t{_mime(p)}")
    if not files:
        lines.append("(no downloads)")
    if partial:
        lines.append(f"({partial} download(s) still in progress)")
    return "\n".join(lines)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True), structured_output=False)
def downloads_read(
    name: str, offset: int = 0, length: int = 20000, include_file: bool = False
) -> list[TextContent | ImageContent | EmbeddedResource]:
    """Reads a downloaded file by its name from downloads_list.

    Returns text: PDF, Word, Excel, PowerPoint, HTML and ZIP contents as
    markdown, and CSV and other text files as they are. Long text comes in pages: pass offset
    and length (characters) for the next part. Images come back as images.
    include_file=true also returns the file itself (up to 5 MB) for clients
    that can open it.
    """
    path = _path(name)
    mime = _mime(path)
    size = path.stat().st_size
    out: list[TextContent | ImageContent | EmbeddedResource] = []
    image = None
    if mime.startswith("image/"):
        try:
            image = _image(path)
        except Exception:  # SVG, or an error page saved under an image name
            image = None
    if image:
        out.append(TextContent(type="text", text=f"{name}: {mime}, {size} bytes"))
        out.append(image)
    else:
        text = _text(path, mime)
        start = max(0, offset)
        end = min(len(text), start + max(1, length))
        header = f"{name}: {mime}, {size} bytes; text characters {start}-{end} of {len(text)}"
        if end < len(text):
            header += f"; next part: offset={end}"
        out.append(TextContent(type="text", text=f"{header}\n\n{text[start:end]}"))
    if include_file:
        if size > MAX_INLINE_BYTES:
            out.append(TextContent(type="text", text=f"File not attached: {size} bytes is over the 5 MB limit."))
        else:
            out.append(
                EmbeddedResource(
                    type="resource",
                    resource=BlobResourceContents(
                        uri=f"file:///downloads/{quote(name)}",
                        mimeType=mime,
                        blob=base64.b64encode(path.read_bytes()).decode(),
                    ),
                )
            )
    return out


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True), structured_output=False)
def downloads_delete(name: str) -> str:
    """Deletes a downloaded file by its name from downloads_list."""
    _path(name).unlink()
    return f"deleted {name}"


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
