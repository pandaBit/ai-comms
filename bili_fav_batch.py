#!/usr/bin/env python3
"""B 站收藏夹全部分区分类 + 舞蹈区视频断点续传批量下载器（防 412 限流版）。

特性：
- 优先使用已拉取的 output/bili_fav_dance_report.json（124 条舞蹈区，114 条有效）直接下载，
  不重复刷收藏夹接口触发 412。
- 遇到 HTTP 412 自动指数退避休眠（15s -> 30s -> 60s）重试，绝不死循环狂刷。
- 磁盘护栏：剩余空间 < 8 GiB 自动暂停，防止塞满磁盘。
- 画质策略：优先 <=1080P 最高码率，合流为 mp4 后自动清理临时 .m4s 文件。
- 断点续传：已存在的 mp4 自动跳过；进度实时写入 progress.json。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import bili_media as bm

PARTITION_OUT_DIR = ROOT / "output" / "bili_fav_by_partition"
DANCE_OUT_DIR = ROOT / "output" / "bili_dance_videos"
PROGRESS_PATH = DANCE_OUT_DIR / "progress.json"
DANCE_REPORT_PATH = ROOT / "output" / "bili_fav_dance_report.json"

MIN_FREE_BYTES = 8 * 1024 * 1024 * 1024  # 8 GiB 磁盘安全底线
MAX_DURATION_SEC = 1800  # 超过 30 分钟的超长教学/合集跳过（单独列出供按需下载）

BILI_PARTITIONS = [
    (129, "舞蹈"),
    (36, "知识"),
    (188, "科技"),
    (160, "生活"),
    (3, "音乐"),
    (4, "游戏"),
    (1, "动画"),
    (5, "娱乐"),
    (181, "影视"),
    (211, "美食"),
    (234, "运动"),
    (223, "汽车"),
    (155, "时尚"),
    (202, "资讯"),
    (217, "动物圈"),
    (119, "鬼畜"),
    (167, "国创"),
    (13, "番剧"),
    (177, "纪录片"),
    (23, "电影"),
    (11, "电视剧"),
]


def _write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def _get_json_with_backoff(cfg: Dict[str, Any], url: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    backoffs = (15, 30, 60)
    last_exc: Optional[Exception] = None
    for attempt in range(len(backoffs) + 1):
        try:
            return bm.http_get_json(cfg, url, params=params)
        except Exception as exc:
            last_exc = exc
            if "412" in str(exc) and attempt < len(backoffs):
                wait = backoffs[attempt]
                _log(f"触发 HTTP 412 限流，退避休眠 {wait}s 后重试...")
                time.sleep(wait)
                continue
            raise
    raise last_exc  # type: ignore[misc]


def _write_partition_md(tid: int, pname: str, items_list: List[Dict[str, Any]]) -> None:
    PARTITION_OUT_DIR.mkdir(parents=True, exist_ok=True)
    valid_count = sum(1 for x in items_list if x.get("title") != "已失效视频")
    md_lines = [
        f"# B 站收藏夹 · {pname}分区（共 {len(items_list)} 条，有效 {valid_count} 条）",
        "",
        "| 收藏日期 | 标题 | UP主 | 时长 | BV号 | 原收藏夹 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for it in items_list:
        t = it.get("fav_time")
        dt = datetime.fromtimestamp(t).strftime("%Y-%m-%d") if isinstance(t, (int, float)) and t > 0 else ""
        m, s = divmod(int(it.get("duration") or 0), 60)
        title_clean = str(it.get("title") or "").replace("|", "｜").replace("\n", " ")
        up_clean = str(it.get("upper") or "").replace("|", "｜")
        folders = it.get("folders") or ([it["folder"]] if it.get("folder") else [])
        folders_str = " / ".join(folders)
        md_lines.append(f"| {dt} | {title_clean} | {up_clean} | {m}:{s:02d} | {it.get('bvid', '')} | {folders_str} |")
    (PARTITION_OUT_DIR / f"{tid:03d}_{pname}.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")


def _fetch_default_by_tid(cfg: Dict[str, Any], media_id: int, tid: int, max_pages: int = 160) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    pn = 1
    while pn <= max_pages:
        res = _get_json_with_backoff(
            cfg,
            bm.API_BASE + "/x/v3/fav/resource/list",
            params={"media_id": media_id, "tid": tid, "pn": pn, "ps": 20, "platform": "web"},
        )
        medias = res.get("medias") or []
        if not medias:
            break
        for m in medias:
            upper = m.get("upper") or {}
            items.append({
                "bvid": str(m.get("bvid") or ""),
                "title": str(m.get("title") or ""),
                "upper": str(upper.get("name") or ""),
                "duration": int(m.get("duration") or 0),
                "fav_time": m.get("fav_time"),
                "folders": ["默认收藏夹"],
            })
        if not res.get("has_more"):
            break
        pn += 1
        time.sleep(0.55)
    return items


def run_classify_slow(cfg: Dict[str, Any], progress: Dict[str, Any], dance_items: List[Dict[str, Any]]) -> None:
    """礼貌限速对默认收藏夹按 21 个一级分区生成完整分类清单（舞蹈区直接复用已拉全的 124 条）。"""
    PARTITION_OUT_DIR.mkdir(parents=True, exist_ok=True)
    progress["phase"] = "classifying"
    progress["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write_json_atomic(PROGRESS_PATH, progress)

    # 先把已拉全的 124 条舞蹈区清单写好
    if dance_items:
        _write_partition_md(129, "舞蹈", dance_items)

    nav = _get_json_with_backoff(cfg, bm.API_BASE + "/x/web-interface/nav")
    if not nav.get("isLogin"):
        raise RuntimeError("B 站未登录")
    mid = nav.get("mid")
    uname = str(nav.get("uname") or "")
    created = _get_json_with_backoff(
        cfg, bm.API_BASE + "/x/v3/fav/folder/created/list-all", params={"up_mid": mid}
    )
    folders = created.get("list") or []
    default_fid = int(folders[0]["id"]) if folders else 0

    ranked: List[Dict[str, Any]] = []
    for tid, pname in BILI_PARTITIONS:
        if tid == 129 and dance_items:
            items_list = dance_items
        else:
            try:
                items_list = _fetch_default_by_tid(cfg, default_fid, tid) if default_fid else []
            except Exception as exc:
                _log(f"分区【{pname}】拉取失败: {exc}")
                items_list = []
            time.sleep(0.6)
        valid_count = sum(1 for x in items_list if x.get("title") != "已失效视频")
        ranked.append({
            "tid": tid,
            "name": pname,
            "total": len(items_list),
            "valid": valid_count,
            "invalid": len(items_list) - valid_count,
        })
        if items_list:
            _write_partition_md(tid, pname, items_list)
        _log(f"分区【{pname}】分类完成：{len(items_list)} 条（有效 {valid_count}）")

    ranked.sort(key=lambda x: x["total"], reverse=True)
    summary_lines = [
        f"# B 站收藏夹全部分区分类总览（{uname}）",
        "",
        f"- 统计时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "- 统计范围：默认收藏夹全量按 21 个一级分区分类（舞蹈区合并全部 20 个自建收藏夹共 124 条）",
        "",
        "| 分区 | tid | 总数 | 有效 | 已失效 | 清单文件 |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for p in ranked:
        if p["total"] == 0:
            continue
        fname = f"{p['tid']:03d}_{p['name']}.md"
        summary_lines.append(f"| {p['name']} | {p['tid']} | {p['total']} | {p['valid']} | {p['invalid']} | `{fname}` |")

    (PARTITION_OUT_DIR / "分类总览.md").write_text("\n".join(summary_lines) + "\n", encoding="utf-8")
    _write_json_atomic(PARTITION_OUT_DIR / "all_partitions_summary.json", {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "uname": uname,
        "partitions": ranked,
    })
    progress["classify_done"] = True
    progress["classify_summary"] = [p for p in ranked if p["total"] > 0]
    progress["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write_json_atomic(PROGRESS_PATH, progress)


def _pick_video_stream_1080p(streams: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    usable = [s for s in streams if s.get("url")]
    if not usable:
        return None
    le_1080 = [s for s in usable if int(s.get("height") or 0) <= 1080]
    pool = le_1080 or usable
    return max(pool, key=lambda s: (int(s.get("height") or 0), int(s.get("bandwidth") or 0)))


def _pick_audio_stream(streams: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    usable = [s for s in streams if s.get("url")]
    if not usable:
        return None
    return max(usable, key=lambda s: int(s.get("bandwidth") or s.get("id") or 0))


def _download_one_dance(cfg: Dict[str, Any], item: Dict[str, Any]) -> Dict[str, Any]:
    bvid = item["bvid"]
    title = item.get("title") or bvid
    upper = item.get("upper") or "unknown"
    t = item.get("fav_time")
    dt = datetime.fromtimestamp(t).strftime("%Y%m%d") if isinstance(t, (int, float)) and t > 0 else "00000000"
    safe_stem = bm.safe_filename(f"{dt}_{upper}_{title}_{bvid}", max_len=110)
    final_mp4 = DANCE_OUT_DIR / f"{safe_stem}.mp4"

    existing = list(DANCE_OUT_DIR.glob(f"*{bvid}*.mp4"))
    if existing and existing[0].stat().st_size > 100 * 1024:
        return {"status": "skipped_exists", "bvid": bvid, "path": str(existing[0]), "bytes": existing[0].stat().st_size}

    dur = int(item.get("duration") or 0)
    if dur > MAX_DURATION_SEC:
        return {"status": "skipped_too_long", "bvid": bvid, "title": title, "duration": dur}

    free_bytes = shutil.disk_usage(str(DANCE_OUT_DIR)).free
    if free_bytes < MIN_FREE_BYTES:
        return {"status": "stopped_low_disk", "bvid": bvid, "free_gb": round(free_bytes / (1024**3), 2)}

    # 获取 view + playurl，遇 412 退避重试
    meta = bm.get_view(cfg, bvid)
    cid = meta["cid"]
    playurl = bm.get_playurl(cfg, bvid, cid, mode="dash")
    dash = playurl.get("dash") or {}
    v_stream = _pick_video_stream_1080p(dash.get("video") or [])
    a_stream = _pick_audio_stream(dash.get("audio") or [])
    if not v_stream or not a_stream:
        return {"status": "failed", "bvid": bvid, "error": "no_dash_stream"}

    tmp_dir = DANCE_OUT_DIR / ".tmp" / bvid
    tmp_dir.mkdir(parents=True, exist_ok=True)
    v_path = tmp_dir / "video.m4s"
    a_path = tmp_dir / "audio.m4s"
    try:
        bm.download_stream(cfg, v_stream["url"], v_path, backup_urls=v_stream.get("backup_url"), timeout=60)
        bm.download_stream(cfg, a_stream["url"], a_path, backup_urls=a_stream.get("backup_url"), timeout=60)
        mux_res = bm.mux_streams(cfg, v_path, a_path, final_mp4)
        if not mux_res.get("ok"):
            return {"status": "failed", "bvid": bvid, "error": str(mux_res)}
        size = final_mp4.stat().st_size
        return {
            "status": "downloaded",
            "bvid": bvid,
            "title": title,
            "height": v_stream.get("height"),
            "path": str(final_mp4),
            "bytes": size,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def run_download_dance(cfg: Dict[str, Any], dance_items: List[Dict[str, Any]], progress: Dict[str, Any]) -> None:
    DANCE_OUT_DIR.mkdir(parents=True, exist_ok=True)
    valid_items = [x for x in dance_items if x.get("title") != "已失效视频" and x.get("bvid")]
    valid_items.sort(key=lambda x: x.get("fav_time") or 0, reverse=True)

    progress["phase"] = "downloading_dance"
    progress["dance_total_valid"] = len(valid_items)
    progress["downloaded"] = 0
    progress["skipped_exists"] = 0
    progress["skipped_too_long"] = []
    progress["failed"] = []
    progress["total_bytes"] = 0
    progress["stopped_reason"] = ""
    progress["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write_json_atomic(PROGRESS_PATH, progress)

    _log(f"开始下载舞蹈区有效视频，共 {len(valid_items)} 条（<=1080P，磁盘底线 8GiB）")
    for idx, item in enumerate(valid_items, 1):
        bvid = item["bvid"]
        res: Dict[str, Any] = {}
        for attempt in range(3):
            try:
                res = _download_one_dance(cfg, item)
                break
            except Exception as exc:
                if "412" in str(exc) and attempt < 2:
                    wait = 20 * (attempt + 1)
                    _log(f"[{idx}/{len(valid_items)}] {bvid} 触发 412，休眠 {wait}s 后重试...")
                    time.sleep(wait)
                    continue
                res = {"status": "failed", "bvid": bvid, "title": item.get("title", ""), "error": str(exc)[:200]}
                break

        st = res.get("status")
        if st == "downloaded":
            progress["downloaded"] += 1
            progress["total_bytes"] += int(res.get("bytes") or 0)
            _log(f"[{idx}/{len(valid_items)}] 下载成功 {bvid} ({res.get('height')}p, {round(res['bytes']/1048576, 1)}MB) {item.get('title', '')[:30]}")
            time.sleep(1.8)
        elif st == "skipped_exists":
            progress["skipped_exists"] += 1
            progress["total_bytes"] += int(res.get("bytes") or 0)
        elif st == "skipped_too_long":
            progress["skipped_too_long"].append(res)
            _log(f"[{idx}/{len(valid_items)}] 跳过超长视频 {bvid} ({res.get('duration')}s) {item.get('title', '')[:30]}")
        elif st == "stopped_low_disk":
            progress["stopped_reason"] = f"剩余磁盘空间不足 8GiB（当前 {res.get('free_gb')}GiB），已安全暂停"
            _log(progress["stopped_reason"])
            break
        else:
            progress["failed"].append(res)
            _log(f"[{idx}/{len(valid_items)}] 失败 {bvid}: {res.get('error')}")
            time.sleep(2.0)

        progress["current_index"] = idx
        progress["free_gb"] = round(shutil.disk_usage(str(DANCE_OUT_DIR)).free / (1024**3), 2)
        progress["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _write_json_atomic(PROGRESS_PATH, progress)

    progress["download_done"] = not bool(progress["stopped_reason"])
    progress["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write_json_atomic(PROGRESS_PATH, progress)
    _log(f"舞蹈区批量下载结束：新下 {progress['downloaded']}，已有跳过 {progress['skipped_exists']}，超长跳过 {len(progress['skipped_too_long'])}，失败 {len(progress['failed'])}")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="B 站收藏夹分区分类与舞蹈区批量下载")
    ap.add_argument("--skip-classify", action="store_true")
    ap.add_argument("--skip-download", action="store_true")
    args = ap.parse_args(argv)

    DANCE_OUT_DIR.mkdir(parents=True, exist_ok=True)
    cfg = bm.load_config()
    progress: Dict[str, Any] = {
        "pid": os.getpid(),
        "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "phase": "starting",
        "classify_done": False,
        "download_done": False,
    }
    _write_json_atomic(PROGRESS_PATH, progress)

    dance_items: List[Dict[str, Any]] = []
    if DANCE_REPORT_PATH.is_file():
        dance_items = json.loads(DANCE_REPORT_PATH.read_text(encoding="utf-8")).get("all_dance_unique") or []

    # 1. 先直接下载舞蹈区视频（使用已拉全的 124 条清单，立即落盘 .mp4）
    if not args.skip_download and dance_items:
        _write_partition_md(129, "舞蹈", dance_items)
        run_download_dance(cfg, dance_items, progress)

    # 2. 再慢速礼貌完成其余 20 个一级分区的全量分类清单（遇 412 自动退避）
    if not args.skip_classify:
        run_classify_slow(cfg, progress, dance_items)

    progress["phase"] = "done" if not progress.get("stopped_reason") else "paused_low_disk"
    progress["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    progress["updated_at"] = progress["finished_at"]
    _write_json_atomic(PROGRESS_PATH, progress)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
