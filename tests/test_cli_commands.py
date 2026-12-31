"""CLI routing checks use the real method signatures without opening external services."""

from unittest.mock import patch

import pytest

from editorial_review.cli import main

SEARCH = "editorial_review.search.UnifiedWeChatSearchEngine"
DRAFTS = "editorial_review.storage.DraftArchiveStore"


@pytest.mark.parametrize(
    ("command", "target", "method"),
    [
        ("drafts list --status active", DRAFTS, "list_drafts"),
        ("drafts show d1", DRAFTS, "get_draft"),
        ("drafts search title", DRAFTS, "search_drafts"),
        ("drafts refresh d1 --source new.md --out v2 --no-pdf", DRAFTS, "refresh_draft"),
        ("drafts status d1 archived", DRAFTS, "set_status"),
        ("drafts import-existing v1 --source old.md", DRAFTS, "import_existing_output"),
        ("drafts stage-to-brain d1", SEARCH, "stage_draft_to_brain"),
        ("search query title --since 2025 --no-sogou", SEARCH, "search"),
        ("search account demo", SEARCH, "search_account"),
        ("search sync-account demo", SEARCH, "sync_account_cache"),
        ("search read a1", SEARCH, "read_article"),
        ("search import-html article.html", SEARCH, "import_html_article"),
        ("search stage-to-brain a1", SEARCH, "stage_article_to_brain"),
        ("search export-archive a1 --out saved", SEARCH, "export_wechat_archive"),
        ("search accounts", SEARCH, "list_accounts"),
        ("search find-account demo", SEARCH, "find_accounts"),
        ("search album demo", SEARCH, "fetch_album"),
        ("search status", SEARCH, "health_status"),
    ],
)
def test_dispatch(command, target, method, tmp_path):
    with patch(target, autospec=True) as factory:
        handler = getattr(factory.return_value, method)
        handler.return_value = {}
        assert main([*command.split(), "--archive-dir", str(tmp_path)]) == 0
        factory.assert_called_once_with(tmp_path)
        handler.assert_called_once()
        if "stage-to-brain" in command:
            assert handler.call_args.kwargs["apply"] is False


def test_fetch_browser_deduplicates_before_limiting(tmp_path):
    urls = tmp_path / "urls.txt"
    urls.write_text("  # ignored\n\nfirst\n second \n", encoding="utf-8")
    with patch(SEARCH, autospec=True) as factory:
        engine = factory.return_value
        engine.fetch_album.return_value = {"hits": [{}, {"url": "third"}, {"url": "fourth"}]}
        engine.fetch_with_browser.return_value = {}
        assert (
            main(
                ["search", "fetch-browser", "first", "--urls-file", str(urls), "--from-album", "album", "--limit", "3"]
            )
            == 0
        )
        engine.fetch_album.assert_called_once_with("album", max_pages=5)
        assert engine.fetch_with_browser.call_args.args == (["first", "second", "third"],)
