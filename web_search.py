#!/usr/bin/env python3
"""轻量零依赖双源联网检索模块（API 源可选 + DuckDuckGo HTML + Bing RSS 自动故障转移 + 网页正文提取）。"""
from __future__ import annotations

import html
import ipaddress
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, List, Optional

_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


def _strip_tags(raw: str) -> str:
    txt = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", raw or "", flags=re.I | re.S)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html.unescape(txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _unwrap_ddg_url(href: str) -> str:
    href = html.unescape(str(href or "").strip())
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urllib.parse.urlparse(href)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        qs = urllib.parse.parse_qs(parsed.query)
        target = qs.get("uddg") or []
        if target:
            return target[0]
    return href


def parse_ddg_html(body: str, max_results: int = 5) -> List[Dict[str, str]]:
    results: List[Dict[str, str]] = []
    title_pat = re.compile(
        r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
        flags=re.I | re.S,
    )
    snip_pat = re.compile(
        r'<a[^>]+class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</a>|<div[^>]+class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</div>',
        flags=re.I | re.S,
    )
    blocks = re.split(r'<div[^>]+class="[^"]*\bresult\b[^"]*"', body or "")
    for blk in blocks[1:]:
        tm = title_pat.search(blk)
        if not tm:
            continue
        url = _unwrap_ddg_url(tm.group(1))
        title = _strip_tags(tm.group(2))
        if not url or not title:
            continue
        sm = snip_pat.search(blk)
        snippet = _strip_tags((sm.group(1) or sm.group(2)) if sm else "")
        results.append({"title": title, "url": url, "snippet": snippet})
        if len(results) >= max_results:
            break
    return results


def parse_bing_rss(body: str, max_results: int = 5) -> List[Dict[str, str]]:
    results: List[Dict[str, str]] = []
    try:
        root = ET.fromstring(body or "")
    except ET.ParseError:
        return []
    for item in root.findall(".//item"):
        title = _strip_tags(item.findtext("title") or "")
        url = (item.findtext("link") or "").strip()
        snippet = _strip_tags(item.findtext("description") or "")
        if not url or not title:
            continue
        results.append({"title": title, "url": url, "snippet": snippet})
        if len(results) >= max_results:
            break
    return results


def _default_http_get(url: str, timeout: int = 12) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _BROWSER_UA,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(2 * 1024 * 1024)
        charset = resp.headers.get_content_charset() or "utf-8"
        return data.decode(charset, errors="ignore")


def _default_http_post_json(url: str, payload: Dict[str, Any], headers: Dict[str, str], timeout: int = 12) -> Dict[str, Any]:
    hdrs = {"Content-Type": "application/json; charset=utf-8", "User-Agent": _BROWSER_UA}
    hdrs.update(headers)
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=hdrs,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(1024 * 1024).decode("utf-8", errors="ignore"))


def _search_api_if_configured(
    query: str,
    max_results: int,
    cfg: Dict[str, Any],
    timeout: int,
    http_post: Callable[..., Dict[str, Any]],
    http_get: Callable[..., str],
) -> tuple[str, List[Dict[str, str]]]:
    # 1. Bocha (博查，中文体验好)
    bocha_env = str(cfg.get("bocha_api_key_env") or "BOCHA_API_KEY")
    bocha_key = os.environ.get(bocha_env, "").strip()
    if bocha_key:
        data = http_post(
            "https://api.bochaai.com/v1/web-search",
            {"query": query, "summary": True, "count": max_results},
            {"Authorization": f"Bearer {bocha_key}"},
            timeout=timeout,
        )
        items = (((data.get("data") or {}).get("webPages") or {}).get("value")) or []
        out = [
            {
                "title": str(it.get("name") or "").strip(),
                "url": str(it.get("url") or "").strip(),
                "snippet": str(it.get("summary") or it.get("snippet") or "").strip(),
            }
            for it in items
            if it.get("url") and it.get("name")
        ][:max_results]
        if out:
            return "bocha", out

    # 2. Tavily
    tavily_env = str(cfg.get("tavily_api_key_env") or "TAVILY_API_KEY")
    tavily_key = os.environ.get(tavily_env, "").strip()
    if tavily_key:
        data = http_post(
            "https://api.tavily.com/search",
            {"api_key": tavily_key, "query": query, "max_results": max_results},
            {},
            timeout=timeout,
        )
        items = data.get("results") or []
        out = [
            {
                "title": str(it.get("title") or "").strip(),
                "url": str(it.get("url") or "").strip(),
                "snippet": str(it.get("content") or "").strip(),
            }
            for it in items
            if it.get("url") and it.get("title")
        ][:max_results]
        if out:
            return "tavily", out

    # 3. Serper (Google results)
    serper_env = str(cfg.get("serper_api_key_env") or "SERPER_API_KEY")
    serper_key = os.environ.get(serper_env, "").strip()
    if serper_key:
        data = http_post(
            "https://google.serper.dev/search",
            {"q": query, "num": max_results},
            {"X-API-KEY": serper_key},
            timeout=timeout,
        )
        items = data.get("organic") or []
        out = [
            {
                "title": str(it.get("title") or "").strip(),
                "url": str(it.get("link") or "").strip(),
                "snippet": str(it.get("snippet") or "").strip(),
            }
            for it in items
            if it.get("link") and it.get("title")
        ][:max_results]
        if out:
            return "serper", out

    return "", []


def search_web(
    query: str,
    max_results: int = 5,
    cfg: Optional[Dict[str, Any]] = None,
    http_get: Optional[Callable[..., str]] = None,
    http_post: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """多源联网检索：可选 API 源（博查/Tavily/Serper）→ DuckDuckGo HTML → Bing RSS 自动切换。"""
    q = str(query or "").strip()
    if not q:
        return {"ok": False, "source": "", "results": [], "errors": ["empty query"]}

    wcfg = dict(cfg or {})
    timeout = int(wcfg.get("timeout_sec") or 12)
    limit = max(1, min(int(max_results or wcfg.get("max_results") or 5), 10))
    sources = list(wcfg.get("sources") or ["api", "duckduckgo", "bing_rss"])
    getter = http_get or _default_http_get
    poster = http_post or _default_http_post_json
    errors: List[str] = []

    for src in sources:
        src_l = str(src or "").strip().lower()
        try:
            if src_l == "api":
                api_name, items = _search_api_if_configured(q, limit, wcfg, timeout, poster, getter)
                if items:
                    return {"ok": True, "source": api_name, "results": items, "errors": errors}
            elif src_l == "duckduckgo":
                url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": q})
                body = getter(url, timeout=timeout)
                items = parse_ddg_html(body, max_results=limit)
                if items:
                    return {"ok": True, "source": "duckduckgo", "results": items, "errors": errors}
                errors.append("duckduckgo: empty results")
            elif src_l == "bing_rss":
                url = "https://www.bing.com/search?" + urllib.parse.urlencode({"q": q, "format": "rss"})
                body = getter(url, timeout=timeout)
                items = parse_bing_rss(body, max_results=limit)
                if items:
                    return {"ok": True, "source": "bing_rss", "results": items, "errors": errors}
                errors.append("bing_rss: empty results")
        except Exception as exc:
            errors.append(f"{src_l}: {str(exc)[:100]}")

    return {"ok": False, "source": "", "results": [], "errors": errors}


def is_safe_public_url(url: str) -> bool:
    """仅允许公开 http/https 网址，防止 SSRF 访问本机或内网地址。"""
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
    except Exception:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.strip().lower()
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
    except Exception:
        return False
    return True


def fetch_url_text(
    url: str,
    max_chars: int = 1800,
    timeout: int = 10,
    http_get: Optional[Callable[..., str]] = None,
) -> str:
    if not is_safe_public_url(url):
        return ""
    getter = http_get or _default_http_get
    try:
        raw = getter(url, timeout=timeout)
        txt = _strip_tags(raw)
        return txt[:max_chars]
    except Exception:
        return ""


def format_search_results(search_res: Dict[str, Any]) -> str:
    items = search_res.get("results") or []
    src = str(search_res.get("source") or "web")
    if not items:
        return ""
    lines = [f"[检索来源: {src}]"]
    for i, it in enumerate(items, 1):
        lines.append(f"{i}. {it.get('title', '')}\n   链接: {it.get('url', '')}\n   摘要: {it.get('snippet', '')}")
    return "\n".join(lines)


_WMO_CODES_ZH = {
    0: "晴", 1: "晴间多云", 2: "多云", 3: "阴",
    45: "雾", 48: "雾凇", 51: "毛毛雨", 53: "小雨", 55: "中雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "强冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "阵雨", 81: "强阵雨", 82: "暴雨", 85: "阵雪", 86: "强阵雪",
    95: "雷阵雨", 96: "雷雨夹冰雹", 99: "强雷雨夹冰雹",
}


def extract_weather_city(raw_text: str) -> str:
    """从自然语言里提取城市名（如「还有我说的是襄阳市的天气」->「襄阳」）。"""
    s = str(raw_text or "").strip()
    # 先剥离常见口语前导词，避免被 greedy 吃进城市名
    s = re.sub(
        r"^(?:还有|其实|但是|不过|我是说|我说的是|我指的是|我想查的是|帮我查一下|帮我查下|帮我搜一下|帮我搜下|重新查一下|重新搜一下|再查一下|再搜一下|查一下|查下|搜一下|搜下|请问|看一下|看下|查询)+",
        "",
        s,
    ).strip()
    m = re.search(r"([\u4e00-\u9fff]{2,6}?)(?:市|区|县)\s*的?\s*(?:最近|未来|这几天|今天|明天|后天|本周|下周)?\s*(?:几天|3天|三天|7天|七天)?\s*的?\s*天气", s)
    if m:
        city = m.group(1)
        for prefix in ("还有", "我说的是", "我是说", "我指的是", "查一下", "查下", "搜一下", "搜下", "请问"):
            if prefix in city:
                city = city.split(prefix)[-1]
        city = re.sub(r"^[的是在查搜看]+|[的吧啊呀呢]+$", "", city).strip()
        if len(city) >= 2:
            return city
    m2 = re.search(r"([\u4e00-\u9fff]{2,6}?)市", s)
    if m2:
        city = m2.group(1)
        for prefix in ("还有", "我说的是", "我是说", "我指的是", "查一下", "查下", "搜一下", "搜下", "请问"):
            if prefix in city:
                city = city.split(prefix)[-1]
        city = city.strip()
        if len(city) >= 2:
            return city
    m3 = re.search(r"([\u4e00-\u9fff]{2,6}?)\s*(?:最近|未来|这几天|今天|明天|后天|本周|下周)?\s*(?:几天|3天|三天|7天|七天)?\s*的?\s*天气", s)
    if m3:
        city = re.sub(r"(?:今天|明天|后天|最近|未来|这几天|本周|下周|搜索|一下|查下|查一下|搜下|搜一下|帮我|实时|查询)$", "", m3.group(1)).strip()
        if len(city) >= 2 and city not in ("搜索", "一下", "查下", "帮我", "最近", "今天", "明天", "未来", "实时", "查询", "天气", "搜下", "重新"):
            return city
    return ""


def fetch_weather(city: str, days: int = 4, timeout: int = 10, http_get: Optional[Callable[..., str]] = None) -> Dict[str, Any]:
    """免 Key 实时结构化天气查询：Open-Meteo 主源 + wttr.in 兜底。"""
    c = str(city or "").strip().rstrip("市")
    if not c:
        return {"ok": False, "source": "", "city": "", "text": "", "errors": ["empty city"]}
    getter = http_get or _default_http_get
    errors: List[str] = []

    # 1. Open-Meteo (geocoding + daily forecast)
    try:
        geo_url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode(
            {"name": c, "count": 1, "language": "zh", "format": "json"}
        )
        geo = json.loads(getter(geo_url, timeout=timeout))
        locs = geo.get("results") or []
        if locs:
            loc = locs[0]
            lat, lon = loc["latitude"], loc["longitude"]
            disp = str(loc.get("name") or c)
            fc_url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode({
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max",
                "forecast_days": max(1, min(int(days), 7)),
                "timezone": "auto",
            })
            fc = json.loads(getter(fc_url, timeout=timeout))
            cur = fc.get("current") or {}
            daily = fc.get("daily") or {}
            dates = daily.get("time") or []
            codes = daily.get("weather_code") or []
            tmaxs = daily.get("temperature_2m_max") or []
            tmins = daily.get("temperature_2m_min") or []
            pops = daily.get("precipitation_probability_max") or []
            winds = daily.get("wind_speed_10m_max") or []
            lines = [f"【{disp}天气】"]
            if cur:
                cur_cond = _WMO_CODES_ZH.get(int(cur.get("weather_code", -1)), "未知")
                lines.append(
                    f"当前：{cur_cond}，{cur.get('temperature_2m')}℃，湿度 {cur.get('relative_humidity_2m')}%，风速 {cur.get('wind_speed_10m')} km/h"
                )
            for i, d_str in enumerate(dates):
                cond = _WMO_CODES_ZH.get(int(codes[i]) if i < len(codes) and codes[i] is not None else -1, "未知")
                lo = tmins[i] if i < len(tmins) else "?"
                hi = tmaxs[i] if i < len(tmaxs) else "?"
                pop = pops[i] if i < len(pops) and pops[i] is not None else None
                wnd = winds[i] if i < len(winds) and winds[i] is not None else None
                extra = []
                if pop is not None:
                    extra.append(f"降水{pop}%")
                if wnd is not None:
                    extra.append(f"风{wnd}km/h")
                suffix = f"（{'，'.join(extra)}）" if extra else ""
                lines.append(f"- {d_str}：{cond}，{lo}℃ ~ {hi}℃{suffix}")
            return {"ok": True, "source": "open-meteo", "city": disp, "text": "\n".join(lines), "errors": errors}
        errors.append("open-meteo: city not found")
    except Exception as exc:
        errors.append(f"open-meteo: {str(exc)[:100]}")

    # 2. wttr.in fallback
    try:
        wttr_url = f"https://wttr.in/{urllib.parse.quote(c)}?format=j1&lang=zh"
        data = json.loads(getter(wttr_url, timeout=timeout))
        cur_list = data.get("current_condition") or []
        weather_list = data.get("weather") or []
        lines = [f"【{c}天气】"]
        if cur_list:
            cc = cur_list[0]
            desc = ((cc.get("lang_zh") or cc.get("weatherDesc") or [{}])[0]).get("value") or ""
            lines.append(
                f"当前：{desc}，{cc.get('temp_C')}℃，湿度 {cc.get('humidity')}%，风速 {cc.get('windspeedKmph')} km/h"
            )
        for day in weather_list[:days]:
            date_s = day.get("date") or ""
            hourly = day.get("hourly") or []
            mid = hourly[len(hourly) // 2] if hourly else {}
            desc = ((mid.get("lang_zh") or mid.get("weatherDesc") or [{}])[0]).get("value") or ""
            lines.append(f"- {date_s}：{desc}，{day.get('mintempC')}℃ ~ {day.get('maxtempC')}℃")
        if len(lines) > 1:
            return {"ok": True, "source": "wttr.in", "city": c, "text": "\n".join(lines), "errors": errors}
        errors.append("wttr.in: empty data")
    except Exception as exc:
        errors.append(f"wttr.in: {str(exc)[:100]}")

    return {"ok": False, "source": "", "city": c, "text": "", "errors": errors}
