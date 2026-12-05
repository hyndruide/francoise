"""Internet tools (web search + page/PDF fetch) for the OpenAI-compatible providers.

Claude uses Anthropic's server-side web tools instead; these run inside the
add-on so Groq, OpenRouter, Ollama, Gemini and custom endpoints can search too.
Search scrapes Bing (DuckDuckGo as fallback): no API key needed.
"""

from __future__ import annotations

import base64
import html
import io
import ipaddress
import logging
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Dict, List

logger = logging.getLogger("chassitant.providers.web_tools")

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
BING_URL = "https://www.bing.com/search"
DDG_URL = "https://html.duckduckgo.com/html/"
MAX_SEARCH_RESULTS = 8
MAX_FETCH_BYTES = 2_000_000
MAX_PDF_BYTES = 25_000_000
MAX_PAGE_CHARS = 12000
MAX_DOCUMENT_LINKS = 40
# Links to these are listed apart in web_fetch's "documents", wherever they sit on the page.
_DOCUMENT_EXT = (".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".zip", ".txt", ".csv")
TIMEOUT = 15

WEB_TOOL_NAMES = ("web_search", "web_fetch")

WEB_TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Recherche sur Internet (actualités, horaires, prix, documentation, informations récentes ou "
                "absentes de Home Assistant). Renvoie titres, liens et extraits."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "La requête de recherche."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": (
                "Lit une page web ou un PDF (URL http/https publique), par exemple un résultat de web_search. "
                "Les liens de la page sont conservés au format [texte](url) et les documents liés (PDF, notices...) "
                "sont listés dans « documents » : rappelle web_fetch sur leur URL pour les lire. "
                "Un contenu long est découpé : rappelle avec next_offset pour lire la suite."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "L'URL complète de la page ou du PDF à lire."},
                    "offset": {
                        "type": "integer",
                        "description": "Position (en caractères) où reprendre la lecture d'un contenu long ; 0 par défaut.",
                    },
                },
                "required": ["url"],
            },
        },
    },
]


# --------------------------------------------------------------------------- #
# SSRF guard: the model must not reach the local network (HA, router, NAS...).
def _is_public_host(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            return False
    return bool(infos)


def _check_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("URL http(s) complète requise.")
    if not _is_public_host(parsed.hostname):
        raise ValueError("Adresse locale ou privée refusée.")
    return url


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_SafeRedirect)


def _open(req: urllib.request.Request) -> Any:
    return _opener.open(req, timeout=TIMEOUT)


# --------------------------------------------------------------------------- #
class _TextExtractor(HTMLParser):
    """HTML -> readable text (scripts, styles and navigation chrome dropped).

    Links keep their target as [text](url) so the model can follow them, and
    links to documents (PDF...) are also collected apart, even from the
    navigation, header and footer, where sites often put their notices.
    """

    _SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "template"}
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table"}

    def __init__(self, base_url: str = "") -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.parts: List[str] = []
        self.title = ""
        self.documents: List[Dict[str, str]] = []
        self._skip = 0
        self._in_title = False
        self._link: Any = None  # (url, [text parts]) of the <a> being read
        self._seen_docs: set = set()

    def _resolve(self, href: str) -> str:
        href = (href or "").strip()
        if not href or href.startswith("#") or href.lower().startswith(("javascript:", "mailto:", "tel:", "data:")):
            return ""
        url = urllib.parse.urljoin(self.base_url, href)
        return url if urllib.parse.urlparse(url).scheme in ("http", "https") else ""

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "a":
            self._link = (self._resolve(dict(attrs).get("href") or ""), [])
        if tag in self._SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self._BLOCK:
            self._newline()

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._link is not None:
            self._close_link()
        if tag in self._SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self._BLOCK:
            self._newline()

    def _newline(self) -> None:
        if self._link is not None:
            self._link[1].append(" ")  # a block inside a link must not split it
        elif not self._skip:
            self.parts.append("\n")

    def _close_link(self) -> None:
        url, chunks = self._link
        self._link = None
        text = re.sub(r"\s+", " ", "".join(chunks)).strip()
        if not url:
            if not self._skip:
                self.parts.append(text)
            return
        path = urllib.parse.unquote(urllib.parse.urlparse(url).path).lower()
        if path.endswith(_DOCUMENT_EXT) and url not in self._seen_docs and len(self.documents) < MAX_DOCUMENT_LINKS:
            self._seen_docs.add(url)
            self.documents.append({"title": text or path.rsplit("/", 1)[-1], "url": url})
        if not self._skip:
            self.parts.append(f"[{text}]({url})" if text else "")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif self._link is not None:
            self._link[1].append(data)  # kept even when skipped: names the document
        elif not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        if self._link is not None:
            self._close_link()
        raw = "".join(self.parts)
        lines = (re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in raw.split("\n"))
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _clean(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def _ddg_url(href: str) -> str:
    """DuckDuckGo wraps result links in //duckduckgo.com/l/?uddg=<url>."""
    href = html.unescape(href)
    if href.startswith("//"):
        href = "https:" + href
    parsed = urllib.parse.urlparse(href)
    if parsed.netloc.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        target = urllib.parse.parse_qs(parsed.query).get("uddg")
        if target:
            return target[0]
    return href


def _bing_url(href: str) -> str:
    """Bing wraps result links in bing.com/ck/a?...&u=a1<base64url(url)>."""
    href = html.unescape(href)
    parsed = urllib.parse.urlparse(href)
    if parsed.netloc.endswith("bing.com") and parsed.path.startswith("/ck/"):
        u = (urllib.parse.parse_qs(parsed.query).get("u") or [""])[0]
        if u.startswith("a1"):
            try:
                b64 = u[2:] + "=" * (-len(u[2:]) % 4)
                return base64.urlsafe_b64decode(b64).decode("utf-8")
            except Exception:
                pass
    return href


_BING_LINK_RE = re.compile(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_BING_SNIPPET_RE = re.compile(r'<p[^>]*>(.*?)</p>', re.S)


def parse_bing_results(page: str) -> List[Dict[str, str]]:
    results = []
    for block in page.split('<li class="b_algo"')[1:]:
        block = block.split("</li>", 1)[0] if "</li>" in block else block
        link = _BING_LINK_RE.search(block)
        if not link:
            continue
        snippet = _BING_SNIPPET_RE.search(block[link.end():])
        results.append({
            "title": _clean(link.group(2)),
            "url": _bing_url(link.group(1)),
            "snippet": re.sub(r"\s*…?\s*Lire la suite$", "…", _clean(snippet.group(1))) if snippet else "",
        })
        if len(results) >= MAX_SEARCH_RESULTS:
            break
    return results


_DDG_RESULT_RE = re.compile(
    r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=<a[^>]+class="result__a"|$)',
    re.S,
)
_DDG_SNIPPET_RE = re.compile(r'class="result__snippet"[^>]*>(.*?)</a>', re.S)


def parse_ddg_results(page: str) -> List[Dict[str, str]]:
    results = []
    for href, title, rest in _DDG_RESULT_RE.findall(page):
        url = _ddg_url(href)
        if "duckduckgo.com/y.js" in url:  # sponsored result
            continue
        snippet = _DDG_SNIPPET_RE.search(rest)
        results.append({
            "title": _clean(title),
            "url": url,
            "snippet": _clean(snippet.group(1)) if snippet else "",
        })
        if len(results) >= MAX_SEARCH_RESULTS:
            break
    return results


def _get_page(req: urllib.request.Request) -> str:
    with _open(req) as resp:
        return resp.read(MAX_FETCH_BYTES).decode("utf-8", errors="replace")


def _search_bing(query: str) -> List[Dict[str, str]]:
    url = BING_URL + "?" + urllib.parse.urlencode({"q": query, "setlang": "fr", "cc": "FR"})
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "fr-FR,fr;q=0.9"})
    return parse_bing_results(_get_page(req))


def _search_ddg(query: str) -> List[Dict[str, str]]:
    body = urllib.parse.urlencode({"q": query, "kl": "fr-fr"}).encode("utf-8")
    req = urllib.request.Request(
        DDG_URL,
        data=body,
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    return parse_ddg_results(_get_page(req))


def web_search(query: str) -> Dict[str, Any]:
    """Keyless search: Bing first, DuckDuckGo if Bing fails or returns nothing."""
    results: List[Dict[str, str]] = []
    for engine in (_search_bing, _search_ddg):
        try:
            results = engine(query)
        except Exception as err:
            logger.warning("web_search via %s failed: %s", engine.__name__, err)
        if results:
            break
    out: Dict[str, Any] = {"query": query, "results": results}
    if not results:
        out["note"] = "Aucun résultat (ou moteur de recherche momentanément indisponible) : reformule la requête."
    return out


def pdf_to_text(data: bytes) -> Dict[str, Any]:
    """Text of a PDF, page by page (pypdf is imported lazily: only PDFs need it)."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return {"error": "Lecture des PDF indisponible (module pypdf absent)."}
    reader = PdfReader(io.BytesIO(data))
    pages = []
    for number, page in enumerate(reader.pages, 1):
        try:
            text = (page.extract_text() or "").strip()
        except Exception as err:  # one broken page must not lose the whole document
            logger.warning("PDF page %s unreadable: %s", number, err)
            text = ""
        if text:
            pages.append(f"--- Page {number} ---\n{text}")
    title = ""
    try:
        title = str((reader.metadata or {}).get("/Title") or "").strip()
    except Exception:
        pass
    out: Dict[str, Any] = {"title": title, "pages": len(reader.pages), "content": "\n\n".join(pages)}
    if not pages:
        out["note"] = "Aucun texte extractible : PDF probablement scanné (images seulement)."
    return out


def _is_pdf(ctype: str, url: str, head: bytes) -> bool:
    return "pdf" in ctype or head.startswith(b"%PDF") or urllib.parse.urlparse(url).path.lower().endswith(".pdf")


def fetch_document(url: str) -> Dict[str, Any]:
    """Whole readable text of a public page or PDF: {"url", "title", "text", "pages"?, "documents"?} or {"error"}."""
    _check_url(url)
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain,application/pdf,*/*"}
    )
    with _open(req) as resp:
        ctype = (resp.headers.get("Content-Type") or "").lower()
        charset = resp.headers.get_content_charset() or "utf-8"
        final_url = resp.geturl()
        head = resp.read(5)
        is_pdf = _is_pdf(ctype, final_url, head)
        limit = MAX_PDF_BYTES if is_pdf else MAX_FETCH_BYTES
        raw = head + resp.read(limit - len(head) + 1)
    result: Dict[str, Any] = {"url": final_url}
    if is_pdf:
        if len(raw) > limit:
            return {"url": final_url, "error": f"PDF trop volumineux (plus de {limit // 1_000_000} Mo)."}
        pdf = pdf_to_text(raw)
        if "error" in pdf:
            return {"url": final_url, **pdf}
        text = pdf.pop("content")
        result.update(pdf)
    else:
        if not any(t in ctype for t in ("text/", "json", "xml")) and ctype:
            return {"url": final_url, "error": f"Contenu non textuel ({ctype})."}
        text = raw[:limit].decode(charset, errors="replace")
        result["title"] = ""
        if "html" in ctype or "<html" in text[:2000].lower():
            parser = _TextExtractor(final_url)
            parser.feed(text)
            text = parser.text()
            result["title"] = parser.title.strip()
            if parser.documents:
                result["documents"] = parser.documents
    result["text"] = text
    return result


def web_fetch(url: str, offset: int = 0) -> Dict[str, Any]:
    result = fetch_document(url)
    if "error" in result:
        return result
    text = result.pop("text")
    offset = max(0, min(int(offset or 0), len(text)))
    end = offset + MAX_PAGE_CHARS
    result["content"] = text[offset:end]
    if offset:
        result["offset"] = offset
    if end < len(text):
        result["next_offset"] = end
        result["note"] = (
            f"Contenu tronqué ({len(text)} caractères au total) : rappelle web_fetch avec "
            f"offset={end} pour lire la suite."
        )
    return result


def execute_web_tool(tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    try:
        if tool_name == "web_search":
            query = str(arguments.get("query") or "").strip()
            if not query:
                return {"error": "query requis"}
            return web_search(query)
        if tool_name == "web_fetch":
            url = str(arguments.get("url") or "").strip()
            if not url:
                return {"error": "url requis"}
            try:
                offset = int(arguments.get("offset") or 0)
            except (TypeError, ValueError):
                offset = 0
            return web_fetch(url, offset)
        return {"error": f"Outil inconnu : {tool_name}"}
    except urllib.error.HTTPError as err:
        return {"error": f"Erreur HTTP {err.code} : {err.reason}"}
    except Exception as err:  # network, DNS, SSRF guard, parsing (HTML or PDF)
        logger.warning("%s failed: %s", tool_name, err)
        return {"error": str(err)}
