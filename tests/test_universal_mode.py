"""Tests for Universal Mode: extended site naming, iframe initiator Referer, and media_src cascade."""
from __future__ import annotations

from unittest.mock import patch

from yt_dlp.utils import DownloadError

from backend.detector import analyze_target, extract_site_name


def test_extract_site_name_all_mainstream_and_specialized_platforms() -> None:
    cases = {
        "https://www.dailymotion.com/video/x8abcde": "Dailymotion",
        "https://dai.ly/x8abcde": "Dailymotion",
        "https://www.tiktok.com/@user/video/1234567890": "TikTok",
        "https://vimeo.com/123456789": "Vimeo",
        "https://www.twitch.tv/videos/123456789": "Twitch",
        "https://www.reddit.com/r/fpv/comments/abc123/test/": "Reddit",
        "https://v.redd.it/xyz123": "Reddit",
        "https://x.com/user/status/1234567890": "X",
        "https://twitter.com/user/status/1234567890": "X",
        "https://fr.pornhub.com/view_video.php?viewkey=ph12345": "Pornhub",
        "https://www.xvideos.com/video.abcdef/demo": "XVideos",
        "https://www.xnxx.com/video-abc123/demo": "XNXX",
        "https://www.youporn.com/watch/12345/demo/": "YouPorn",
        "https://www.redtube.com/12345": "RedTube",
        "https://fr.spankbang.com/abc12/video/demo": "SpankBang",
        "https://www.eporner.com/hd-porn/abc123/demo/": "Eporner",
        "https://rumble.com/v12345-demo.html": "Rumble",
        "https://odysee.com/@channel/video": "Odysee",
        "https://www.bilibili.com/video/BV1xx411c7mD": "BiliBili",
        "https://www.arte.tv/fr/videos/123456-000-A/doc/": "Arte",
        "https://www.france.tv/documentaires/test.html": "FranceTV",
        "https://blog-independant.exemple.fr/page/1": "blog-independant.exemple.fr",
    }
    for url, expected in cases.items():
        assert extract_site_name(url) == expected, f"{url} -> expected {expected}"


def test_cascade_falls_back_to_intercepted_hls_with_iframe_initiator_referer() -> None:
    seen_headers: dict[str, dict[str, str]] = {}

    def fake_extract(url, headers, cookies, flat_playlist=False):
        seen_headers[url] = dict(headers)
        if "cours-prive.exemple.fr" in url:
            raise DownloadError("ERROR: Unsupported URL: https://cours-prive.exemple.fr/lecon-4")
        return {
            "title": "HLS Master",
            "formats": [
                {"format_id": "1080", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 1080},
                {"format_id": "720", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 720},
            ],
        }

    streams = [
        {
            "url": "https://cdn-video.io/hls/master.m3u8",
            "stream_type": "hls",
            "initiator": "https://player.cdn-video.io",
            "drm_suspected": False,
        }
    ]
    with patch("backend.detector._ytdlp_extract", side_effect=fake_extract), patch(
        "backend.detector._check_manifest_drm", return_value=False
    ):
        res = analyze_target(
            "https://cours-prive.exemple.fr/lecon-4",
            page_url="https://cours-prive.exemple.fr/lecon-4",
            fallback_title="Leçon 4",
            target_kind="iframe",
            intercepted_streams=streams,
        )

    assert res["status"] == "ok"
    assert res["mode"] == "intercepted_stream"
    assert res["resolved_referer"] == "https://player.cdn-video.io"
    assert seen_headers["https://cdn-video.io/hls/master.m3u8"]["Referer"] == "https://player.cdn-video.io"
    assert any(q["value"] == "1080" for q in res["qualities"])


def test_cascade_falls_back_to_direct_video_media_src_on_unknown_site() -> None:
    def fake_extract(url, headers, cookies, flat_playlist=False):
        if "blog-perso.exemple.fr" in url:
            raise DownloadError("ERROR: Unsupported URL: https://blog-perso.exemple.fr/article")
        return {
            "title": "Clip MP4",
            "formats": [
                {"format_id": "mp4", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 720},
            ],
        }

    with patch("backend.detector._ytdlp_extract", side_effect=fake_extract), patch(
        "backend.detector._check_manifest_drm", return_value=False
    ):
        res = analyze_target(
            "https://blog-perso.exemple.fr/article",
            page_url="https://blog-perso.exemple.fr/article",
            fallback_title="Article Vidéo",
            target_kind="player",
            media_src="https://static.exemple.fr/clip.mp4",
        )

    assert res["status"] == "ok"
    assert res["mode"] == "direct_media_src"
    assert res["url"] == "https://static.exemple.fr/clip.mp4"
    assert res["title"] == "Article Vidéo"
