"""统一公众号与 brain 知识库检索引擎（brain_library + 公众号归档库 + 本地库 + 合集 + 真实浏览器采集 + 搜狗低频兜底）。"""

from .album import WeChatAlbumFetcher, extract_album_links_from_html, parse_album_url
from .brain_bridge import BrainLibraryBridge
from .browser_fetch import fetch_articles_with_browser
from .engine import UnifiedWeChatSearchEngine
from .local_corpus import LocalArticleStore
from .models import ArticleDocument, ChannelReport, SearchHit, normalize_date_bound
from .orangepi_bridge import OrangePiWeMpBridge
from .sogou_weixin import SogouWeixinSearcher, parse_sogou_results_html

__all__ = [
    "ArticleDocument",
    "BrainLibraryBridge",
    "ChannelReport",
    "LocalArticleStore",
    "OrangePiWeMpBridge",
    "SearchHit",
    "SogouWeixinSearcher",
    "UnifiedWeChatSearchEngine",
    "WeChatAlbumFetcher",
    "extract_album_links_from_html",
    "fetch_articles_with_browser",
    "normalize_date_bound",
    "parse_album_url",
    "parse_sogou_results_html",
]
