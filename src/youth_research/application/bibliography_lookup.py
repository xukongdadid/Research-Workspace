"""Public bibliography lookup and local PDF identifier extraction."""
import html
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import urlopen
from xml.etree import ElementTree

from .task_calendar_service import ValidationError

DOI = r"10\.\d{4,9}/[^\s]+"
ARXIV = r"(?:\d{4}\.\d{4,5}|[a-z-]+/\d{7})(?:v\d+)?"


def parse_identifier(raw: str) -> tuple[str, str]:
    value = raw.strip()
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value, flags=re.I)
    if re.fullmatch(DOI, doi):
        return "doi", doi.lower()
    arxiv = re.sub(r"^(?:arxiv:\s*|https?://arxiv\.org/(?:abs|pdf)/)", "", value, flags=re.I)
    arxiv = re.sub(r"\.pdf$", "", arxiv, flags=re.I)
    if re.fullmatch(ARXIV, arxiv, re.I):
        return "arxiv", arxiv.lower()
    raise ValidationError("请输入有效的 DOI 或 arXiv 编号")


def _request(url, timeout):
    with urlopen(url, timeout=timeout) as response:
        return response.status, response.read()


def _crossref(body):
    record = json.loads(body)["message"]
    year = next((record[key]["date-parts"][0][0] for key in
                 ("published-print", "published-online", "created")
                 if record.get(key, {}).get("date-parts")), None)
    return dict(
        title=record["title"][0],
        authors="; ".join(" ".join(filter(None, (author.get("given"), author.get("family"))))
                          for author in record.get("author", [])),
        publication_year=year,
        venue=(record.get("container-title") or [""])[0],
        doi=record.get("DOI"), url=record.get("URL"),
        abstract=html.unescape(re.sub(r"<[^>]+>", " ", record.get("abstract") or "")).strip(),
    )


def _arxiv(body):
    ns = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    root = ElementTree.fromstring(body)
    if root.tag != "{http://www.w3.org/2005/Atom}feed":
        raise ValueError("Expected Atom feed")
    entry = root.find("a:entry", ns)
    if entry is None:
        raise ValidationError("未找到该编号对应的公开题录信息")
    return dict(
        title=" ".join(entry.findtext("a:title", "", ns).split()),
        authors="; ".join(node.text.strip() for node in entry.findall("a:author/a:name", ns)),
        publication_year=int(entry.findtext("a:published", "", ns)[:4]),
        venue="arXiv", url=entry.findtext("a:id", namespaces=ns),
        doi=entry.findtext("arxiv:doi", namespaces=ns),
        abstract=" ".join(entry.findtext("a:summary", "", ns).split()),
    )


class BibliographyLookupService:
    def __init__(self, transport=_request):
        self.transport = transport

    def lookup(self, identifier, *, confirmed=False):
        kind, normalized = parse_identifier(identifier)
        encoded = quote(normalized, safe="")
        url = (f"https://api.crossref.org/works/{encoded}" if kind == "doi"
               else f"https://export.arxiv.org/api/query?id_list={encoded}")
        result = dict(requires_confirmation=confirmed is not True, kind=kind,
                      normalized_id=normalized, target_url=url)
        if confirmed is not True:
            return result
        try:
            status, body = self.transport(url, timeout=15.0)
        except HTTPError as error:
            status, body = error.code, b""
        except (OSError, URLError) as error:
            if isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError):
                raise ValidationError("联网查询题录超时，请稍后重试") from None
            raise ValidationError("联网查询题录失败，请检查网络连接") from None
        if status == 404:
            raise ValidationError("未找到该编号对应的公开题录信息")
        if status != 200:
            raise ValidationError(f"公开题录服务请求失败（HTTP {status}）")
        try:
            metadata = _crossref(body) if kind == "doi" else _arxiv(body)
            if not isinstance(metadata["title"], str) or not metadata["title"].strip():
                raise ValueError("Missing title")
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, ElementTree.ParseError):
            raise ValidationError("公开题录服务返回了无法解析的数据") from None
        return {**result, **metadata}

    def extract_from_pdf(self, path):
        from pypdf import PdfReader

        try:
            with path.open("rb") as stream:
                reader = PdfReader(stream)
                if reader.is_encrypted:
                    raise ValidationError("无法从加密 PDF 提取编号")
                content = "\n".join(page.extract_text() or "" for page in reader.pages[:3])
        except FileNotFoundError:
            raise ValidationError("PDF 文件不存在") from None
        except ValidationError:
            raise
        except Exception:
            raise ValidationError("无法读取 PDF，请检查文件是否损坏") from None
        dois = (match.rstrip(".,;:)]}>").lower()
                for match in re.findall(r"""10\.\d{4,9}/[^\s<>"']+""", content))
        arxiv = re.findall(rf"(?<![\w./])(?:arxiv:\s*|https?://arxiv\.org/(?:abs|pdf)/)?({ARXIV})(?!\d)", content, re.I)
        return dict(dois=list(dict.fromkeys(dois)), arxiv_ids=list(dict.fromkeys(x.lower() for x in arxiv)))
