"""中国科大与团学专名知识库加载、检索、核验与持久化写入接口。"""

from .store import DEFAULT_KB_PATH, EntityKnowledgeBase, validate_kb

__all__ = ["DEFAULT_KB_PATH", "EntityKnowledgeBase", "validate_kb"]
