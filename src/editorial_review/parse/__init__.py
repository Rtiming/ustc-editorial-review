"""离线稿件解析入口。"""

from .normalize import parse_snapshot
from .wechat_html import parse_wechat_html

__all__ = ["parse_snapshot", "parse_wechat_html"]
