"""bili_media 单元测试：全部 mock urllib，不发起真实网络请求。"""
from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import bili_media as bm
import comms_api_server


class _FakeHeaders(dict):
    def get_content_charset(self):
        return "utf-8"


class _FakeResponse:
    def __init__(self, payload, headers=None):
        self._data = payload if isinstance(payload, bytes) else str(payload).encode("utf-8")
        self._pos = 0
        self.headers = _FakeHeaders(headers or {})

    def read(self, size=-1):
        if size is None or size < 0:
            out = self._data[self._pos:]
            self._pos = len(self._data)
            return out
        out = self._data[self._pos:self._pos + size]
        self._pos += len(out)
        return out

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def close(self):
        pass


def make_urlopen(routes):
    """routes: [(url_substring, payload_or_exception, headers), ...]"""
    calls = []

    def fake_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        calls.append({"url": url, "req": req, "timeout": timeout})
        for route in routes:
            needle, payload = route[0], route[1]
            headers = route[2] if len(route) > 2 else {}
            if needle in url:
                if isinstance(payload, BaseException):
                    raise payload
                return _FakeResponse(payload, headers)
        raise AssertionError("unexpected request: %s" % url)

    return fake_urlopen, calls


def json_body(data):
    return json.dumps({"code": 0, "data": data}, ensure_ascii=False)


class _FakeOpener:
    def __init__(self, location):
        self.location = location
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append(req)
        raise urllib.error.HTTPError(
            req.full_url, 302, "Found", {"Location": self.location}, io.BytesIO(b"")
        )


class TestBiliMedia(unittest.TestCase):
    def setUp(self):
        self.real_load_cookie = bm.load_cookie
        self.cookie_patch = patch.object(bm, "load_cookie", return_value="")
        self.cookie_patch.start()
        self.addCleanup(self.cookie_patch.stop)

    # ---------- 链接解析 ----------
    def test_parse_bv_url_with_page(self):
        parsed = bm.parse_bili_url("https://www.bilibili.com/video/BV1xx411c7mD?p=2&t=3")
        self.assertEqual(parsed["bvid"], "BV1xx411c7mD")
        self.assertIsNone(parsed["aid"])
        self.assertEqual(parsed["page"], 2)
        self.assertEqual(parsed["final_url"], "https://www.bilibili.com/video/BV1xx411c7mD?p=2")

    def test_parse_av_url(self):
        parsed = bm.parse_bili_url("https://www.bilibili.com/video/av170001/?p=3")
        self.assertIsNone(parsed["bvid"])
        self.assertEqual(parsed["aid"], 170001)
        self.assertEqual(parsed["page"], 3)

    def test_parse_b23_short_link_without_following_302(self):
        target = "https://www.bilibili.com/video/BV1xx411c7mD?p=2"
        opener = _FakeOpener(target)
        self.assertIsNone(
            bm._NoRedirectHandler().redirect_request(None, None, 302, "Found", {"Location": target}, target)
        )
        with patch.object(bm.urllib.request, "build_opener", return_value=opener):
            parsed = bm.parse_bili_url("https://b23.tv/aB3xYz")
        self.assertEqual(parsed["bvid"], "BV1xx411c7mD")
        self.assertEqual(parsed["page"], 2)
        self.assertEqual(parsed["final_url"], target)
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(opener.requests[0].get_method(), "GET")

    def test_parse_invalid_urls(self):
        bad_urls = [
            "https://www.bilibili.com/video/BV123",
            "https://www.bilibili.com/video/av0",
            "https://www.bilibili.com/video/BV1xx411c7mD?p=0",
            "https://www.bilibili.com/video/BV1xx411c7mD?p=abc",
            "https://example.com/video/BV1xx411c7mD",
            "ftp://www.bilibili.com/video/BV1xx411c7mD",
        ]
        for url in bad_urls:
            with self.subTest(url=url), self.assertRaises(ValueError):
                bm.parse_bili_url(url)

    # ---------- WBI ----------
    def test_wbi_self_test_and_vectors(self):
        self.assertTrue(bm.wbi_self_test())
        mixin = bm.get_mixin_key("7cd084941338484aae1ad9425b84077c4932caff0ff746eab6f01bf08b7004ee")
        self.assertEqual(mixin, "ea1db124af3c7062474693fa704f4ff8")
        signed = bm.sign_wbi({"foo": "bar", "baz": "qux"}, mixin, wts=1700000000)
        self.assertEqual(signed["w_rid"], "34cf31f6a3f65b23d16b9a5b542f59a8")
        self.assertEqual(signed["wts"], 1700000000)

    # ---------- 元数据 ----------
    def test_get_view_metadata_and_page_cid(self):
        view = {
            "bvid": "BV1xx411c7mD", "aid": 12345, "title": "标题", "desc": "简介",
            "pic": "https://pic", "pubdate": 1700000000, "duration": 600,
            "owner": {"mid": 7, "name": "UP"},
            "pages": [
                {"page": 1, "cid": 111, "part": "上"},
                {"page": 2, "cid": 222, "part": "下"},
            ],
        }
        fake, calls = make_urlopen([("/x/web-interface/view", json_body(view))])
        with patch.object(bm.urllib.request, "urlopen", fake):
            meta = bm.get_view({}, "BV1xx411c7mD", page=2)
            meta_url = bm.get_view({}, "https://www.bilibili.com/video/BV1xx411c7mD?p=2")
        self.assertEqual(meta["title"], "标题")
        self.assertEqual(meta["cid"], 222)
        self.assertEqual(meta["page"], 2)
        self.assertEqual(meta["owner"]["name"], "UP")
        self.assertEqual(len(meta["pages"]), 2)
        self.assertEqual(meta_url["cid"], 222)
        self.assertTrue(all("bvid=BV1xx411c7mD" in c["url"] for c in calls))

    # ---------- 字幕 ----------
    def test_get_subtitles_and_json_to_srt(self):
        player = {"subtitle": {"subtitles": [{
            "lan": "zh-CN", "lan_doc": "中文", "subtitle_url": "//i0.hdslb.com/bfs/sub.json",
        }]}}
        sub_json = {"body": [
            {"from": 1.2, "to": 3.456, "location": 2, "content": "<c>你好</c>世界"},
            {"from": 60.0, "to": 61.0, "location": 2, "content": "OK"},
        ]}
        fake, _ = make_urlopen([
            ("/x/player/v2", json_body(player)),
            ("/bfs/sub.json", json.dumps(sub_json, ensure_ascii=False)),
        ])
        with tempfile.TemporaryDirectory() as td:
            with patch.object(bm.urllib.request, "urlopen", fake):
                tracks = bm.get_subtitles({}, "BV1xx411c7mD", 222)
                self.assertEqual(len(tracks), 1)
                self.assertEqual(tracks[0]["subtitle_url"], "https://i0.hdslb.com/bfs/sub.json")
                saved = bm.download_subtitle({}, tracks[0]["subtitle_url"], td, lang="zh-CN")
            srt = Path(saved["srt"]).read_text(encoding="utf-8")
            raw = json.loads(Path(saved["json"]).read_text(encoding="utf-8"))
        self.assertIn("00:00:01,200 --> 00:00:03,456", srt)
        self.assertIn("你好世界", srt)
        self.assertIn("00:01:00,000 --> 00:01:01,000", srt)
        self.assertEqual(len(raw["body"]), 2)

    def test_subtitle_fallback_to_danmaku_view(self):
        empty = {"subtitle": {"subtitles": []}}
        xml = b'<?xml version="1.0"?><i><d p="1.5,1,25,16777215,0,0,0,0">hello</d></i>'
        fake, calls = make_urlopen([
            ("/x/player/v2", json_body(empty)),
            ("/x/player/wbi/v2", urllib.error.HTTPError("u", 412, "Precondition Failed", {}, io.BytesIO(b""))),
            ("/x/v2/dm/view", xml),
        ])
        with patch.object(bm, "get_wbi_keys", return_value={"mixin_key": "m" * 32}), \
             patch.object(bm.urllib.request, "urlopen", fake):
            tracks = bm.get_subtitles({}, "BV1xx411c7mD", 222)
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["lan"], "danmaku")
        self.assertEqual(tracks[0]["body"][0]["content"], "hello")
        self.assertTrue(any("/x/v2/dm/view" in c["url"] for c in calls))

    def test_srt_rejects_unsafe_xml_entities_in_danmaku(self):
        xml = b'<?xml version="1.0"?><!DOCTYPE i [<!ENTITY x "boom">]><i><d p="1,1,25,0,0,0,0,0">&x;</d></i>'
        self.assertEqual(bm._danmaku_to_track(xml), [])

    # ---------- 播放地址 ----------
    def test_get_playurl_dash_and_mp4(self):
        dash_data = {"dash": {"duration": 100, "video": [{
            "id": 64, "url": "https://v", "bandwidth": 900, "width": 1920, "height": 1080,
        }], "audio": [{"id": 30216, "url": "https://a", "bandwidth": 200}]}}
        mp4_data = {"durl": [{"url": "https://m", "size": 123, "backup_url": ["https://m2"]}]}
        fake, calls = make_urlopen([
            ("/x/player/playurl?bvid=BV1xx411c7mD&cid=222&qn=64&fnval=16", json_body(dash_data)),
            ("fnval=1", json_body(mp4_data)),
        ])
        with patch.object(bm.urllib.request, "urlopen", fake):
            dash = bm.get_playurl({}, "BV1xx411c7mD", 222, "dash")
            mp4 = bm.get_playurl({}, "BV1xx411c7mD", 222, "mp4")
        self.assertEqual(dash["dash"]["video"][0]["url"], "https://v")
        self.assertEqual(dash["dash"]["audio"][0]["id"], 30216)
        self.assertEqual(mp4["durl"][0]["backup_url"], ["https://m2"])
        dash_url, mp4_url = calls[0]["url"], calls[1]["url"]
        self.assertIn("fnval=16", dash_url)
        self.assertIn("fnval=1", mp4_url)
        self.assertIn("platform=html5", mp4_url)
        self.assertIn("high_quality=1", mp4_url)
        self.assertNotIn("w_rid", dash_url)

    def test_get_playurl_falls_back_to_wbi_endpoint(self):
        nav = {"wbi_img": {
            "img_url": "https://i0.hdslb.com/7cd084941338484aae1ad9425b84077c.jpg",
            "sub_url": "https://i0.hdslb.com/4932caff0ff746eab6f01bf08b7004ee.png",
        }}
        dash_data = {"dash": {"video": [{"id": 64, "url": "https://v"}], "audio": []}}
        fake, calls = make_urlopen([
            ("/x/player/playurl?", urllib.error.HTTPError("u", 412, "Precondition Failed", {}, io.BytesIO(b""))),
            ("/x/web-interface/nav", json_body(nav)),
            ("/x/player/wbi/playurl", json_body(dash_data)),
        ])
        with patch.object(bm.urllib.request, "urlopen", fake):
            result = bm.get_playurl({}, "BV1xx411c7mD", 222, "dash")
        self.assertEqual(result["dash"]["video"][0]["url"], "https://v")
        wbi_url = calls[-1]["url"]
        self.assertIn("w_rid=", wbi_url)
        self.assertIn("wts=", wbi_url)

    def test_load_cookie_from_config_file_and_secrets(self):
        with tempfile.TemporaryDirectory() as td:
            cookie_file = Path(td) / "cookie.txt"
            cookie_file.write_text("FROM_FILE=1\n", encoding="utf-8")
            secrets = Path(td) / ".secrets.json"
            secrets.write_text(json.dumps({"bilibili_cookie": "FROM_SECRETS=1"}), encoding="utf-8")
            cfg = {"paths": {"bili_cookie_file": str(cookie_file)}}
            with patch.object(bm, "SECRETS_PATH", secrets):
                self.assertEqual(self.real_load_cookie(cfg), "FROM_FILE=1")
                self.assertEqual(self.real_load_cookie({}), "FROM_SECRETS=1")

    # ---------- 下载 ----------
    def test_download_stream_headers_backup_and_no_cookie_leak(self):
        secret = "SECRET_COOKIE_VALUE"
        first = urllib.error.URLError("primary down")
        fake, calls = make_urlopen([
            ("primary.m4s", first),
            ("backup.m4s", b"0123456789"),
        ])
        with patch.object(bm, "load_cookie", return_value=secret), \
             patch.object(bm.urllib.request, "urlopen", fake):
            with tempfile.TemporaryDirectory() as td:
                out = Path(td) / "audio.m4s"
                result = bm.download_stream(
                    {}, "https://cdn.example/primary.m4s", out,
                    backup_urls=["https://cdn.example/backup.m4s"],
                )
                self.assertEqual(out.read_bytes(), b"0123456789")
        self.assertEqual(len(calls), 2)
        req = calls[1]["req"]
        self.assertEqual(req.get_header("User-agent"), bm.BILI_UA)
        self.assertEqual(req.get_header("Referer"), bm.BILI_REFERER)
        self.assertEqual(req.get_header("Cookie"), secret)
        self.assertNotIn(secret, json.dumps(result, ensure_ascii=False))
        self.assertNotIn(secret, calls[1]["url"])

    # ---------- 高层 run ----------
    def test_run_info_only_does_not_download_media(self):
        meta = {
            "bvid": "BV1xx411c7mD", "aid": 12345, "title": "标题", "desc": "", "pic": "",
            "pubdate": 0, "duration": 10, "owner": {}, "page": 2, "cid": 222,
            "pages": [{"page": 1, "cid": 111, "part": "a"}, {"page": 2, "cid": 222, "part": "b"}],
        }
        with tempfile.TemporaryDirectory() as td:
            with patch.object(bm, "get_view", return_value=meta) as get_view, \
                 patch.object(bm, "get_playurl", side_effect=AssertionError("must not fetch playurl")) as get_playurl, \
                 patch.object(bm, "download_stream", side_effect=AssertionError("must not download")) as download_stream:
                report = bm.run(
                    {}, "https://www.bilibili.com/video/BV1xx411c7mD?p=2",
                    actions=["info"], out_dir=td,
                )
            workdir = Path(td) / "BV1xx411c7mD"
            self.assertTrue((workdir / "metadata.json").exists())
            self.assertTrue((workdir / "download_report.json").exists())
            self.assertFalse((workdir / "audio.m4s").exists())
            self.assertFalse((workdir / "video.m4s").exists())
            self.assertFalse((workdir / "combined.mp4").exists())
            self.assertEqual(json.loads((workdir / "metadata.json").read_text())["cid"], 222)
            self.assertTrue(report["ok"])
            get_view.assert_called_once()
            get_playurl.assert_not_called()
            download_stream.assert_not_called()

    # ---------- 安全文件名 / mux ----------
    def test_safe_filename_and_safe_join(self):
        self.assertEqual(bm.safe_filename("../../etc/passwd"), "etc_passwd")
        self.assertEqual(bm.safe_filename("a/b\\c:d"), "a_b_c_d")
        with tempfile.TemporaryDirectory() as td:
            joined = bm.safe_join(td, "../../evil")
            self.assertEqual(joined.parent, Path(td).resolve())
        self.assertEqual(bm.safe_join(Path("/tmp"), "").name, "item")

    def test_mux_uses_list_args_without_shell(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs

            class P:
                returncode = 0
                stderr = ""

            return P()

        with patch.object(bm.shutil, "which", return_value="/usr/bin/ffmpeg"), \
             patch.object(bm.subprocess, "run", side_effect=fake_run):
            result = bm.mux_streams({}, "v.m4s", "a.m4s", "out.mp4", lang="zh-CN")
        self.assertTrue(result["ok"])
        self.assertIsInstance(captured["cmd"], list)
        self.assertNotIn("shell", captured["kwargs"])
        self.assertIn("-map", captured["cmd"])
        self.assertIn("out.mp4", captured["cmd"])


class BiliAPITests(unittest.TestCase):
    class _Handler:
        def __init__(self):
            self.code = None
            self.payload = None

        def _send_json(self, code, payload):
            self.code = code
            self.payload = payload

    def test_parse_get(self):
        handler = self._Handler()
        comms_api_server._dispatch_bili_get(
            handler, "/api/bili/parse", {"url": ["https://www.bilibili.com/video/BV1xx411c7mD"]},
        )
        self.assertEqual(handler.code, 200)
        self.assertEqual(handler.payload["parsed"]["bvid"], "BV1xx411c7mD")

    def test_run_post_uses_bili_media(self):
        cfg = {"bili": {"enabled": True, "default_mode": "dash", "ffmpeg": True}}
        with patch.object(comms_api_server.store, "load_config", return_value=cfg), \
             patch.object(comms_api_server.bili_media, "run", return_value={"ok": True, "files": {}}) as run:
            handler = self._Handler()
            comms_api_server._dispatch_bili_post(
                handler, "/api/bili/info",
                {"url": "https://www.bilibili.com/video/BV1xx411c7mD"},
            )
        self.assertEqual(handler.code, 200)
        self.assertTrue(handler.payload["ok"])
        self.assertEqual(run.call_args.kwargs["actions"], ["info"])


if __name__ == "__main__":
    unittest.main()
