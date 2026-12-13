"""
name: "网页监控"
cron: "0 0 9 * * *"
"""

import re

import requests
from bs4 import BeautifulSoup
from soupsieve import SelectorSyntaxError

from common import Session, TaskContext

NAME = "网页监控"
ENV_KEY = "WEB_MONITOR"
MOCK_CONFIG = '{"pages": [{"url": "https://example.com", "selector": "h1", "proxy": false, "last_value": ""}]}'

DEFAULT_SELECTOR = "title"


def detect_encoding(resp: requests.Response, configured: str | None = None) -> str:
    """确定网页解码编码：优先配置值 -> Content-Type -> HTML meta -> apparent_encoding -> utf-8。"""
    encoding = (configured or "").strip()

    if not encoding:
        content_type = resp.headers.get("content-type", "")
        match = re.search(r"charset=([^\s;\"']+)", content_type, re.IGNORECASE)
        if match:
            encoding = match.group(1).strip()

    if not encoding:
        head = resp.content[:2048].decode("ascii", errors="ignore")
        match = re.search(r"charset=[\"']?([a-zA-Z0-9_-]+)", head, re.IGNORECASE)
        if match:
            encoding = match.group(1).strip()

    if not encoding:
        encoding = resp.apparent_encoding or "utf-8"

    if encoding.lower() in {"gb2312", "gbk"}:
        return "gb18030"
    return encoding


def extract_value(html: str, selector: str = DEFAULT_SELECTOR, index: int = 0, attr: str | None = None) -> str:
    """按 CSS 选择器提取网页内容（支持正负索引及可选属性提取）。"""
    soup = BeautifulSoup(html, "html.parser")
    try:
        elements = soup.select(selector)
    except (SelectorSyntaxError, ValueError, NotImplementedError) as err:
        print(f"CSS 选择器语法无效 ({selector!r}): {err}")
        return ""

    if not elements:
        return ""

    try:
        target = elements[index]
    except IndexError:
        print(f"选择器 {selector!r} 匹配到 {len(elements)} 个元素, 索引 {index} 越界")
        return ""

    if attr:
        val = target.get(attr)
        raw = " ".join(val) if isinstance(val, list) else str(val or "")
    else:
        raw = target.get_text(" ", strip=True)

    return re.sub(r"\s+", " ", raw).strip()


def main():
    ctx = TaskContext(ENV_KEY, NAME, MOCK_CONFIG)

    pages = ctx.data.get("pages")
    if not isinstance(pages, list) or not pages:
        print(f"{ENV_KEY} 中未配置 pages 列表, 跳过")
        return

    sessions: dict[bool, Session] = {}

    def get_session(use_proxy: bool) -> Session:
        if use_proxy not in sessions:
            s = Session(randomUA=False, proxy=use_proxy)
            s.headers.update(
                {
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                }
            )
            sessions[use_proxy] = s
        return sessions[use_proxy]

    updates: list[str] = []

    for item in pages:
        if not isinstance(item, dict):
            continue

        url = str(item.get("url") or "").strip()
        if not url:
            print(f"跳过无效页面配置: {item}")
            continue

        use_proxy = bool(item.get("proxy", False))
        selector = str(item.get("selector") or "").strip() or DEFAULT_SELECTOR
        try:
            index = int(item.get("index", 0))
        except (TypeError, ValueError):
            index = 0
        attr = str(item.get("attr") or "").strip() or None
        encoding = str(item.get("encoding") or "").strip() or None
        label = str(item.get("name") or "").strip()

        session = get_session(use_proxy)

        try:
            resp = session.get(url)
        except requests.RequestException as err:
            print(f"请求失败 ({url}): {err}")
            continue

        if resp.status_code != 200:
            print(f"请求失败 ({url}), 状态码: {resp.status_code}")
            continue

        decoded_encoding = detect_encoding(resp, configured=encoding)
        html = resp.content.decode(decoded_encoding, errors="replace")
        value = extract_value(html, selector=selector, index=index, attr=attr)
        if not value:
            print(f"未解析到目标内容 ({label or url}, selector={selector!r})")
            continue

        last_value = str(item.get("last_value") or "").strip()
        if value != last_value:
            print(f"内容变化 ({label or url}): {last_value or '(首次记录)'} -> {value}")
            item["last_value"] = value

            lines = []
            if label:
                lines.append(f"[{label}]")
            if last_value:
                lines.append(f"原内容: {last_value}")
                lines.append(f"新内容: {value}")
            else:
                lines.append(f"当前内容: {value}")
            lines.append(url)
            updates.append("\n".join(lines))
        else:
            print(f"内容无变化 ({label or url}): {value}")

    if updates:
        ctx.notify_and_save(f"{NAME}\n\n" + "\n\n".join(updates))
    else:
        print("所有监控网页均无变化, 不通知")


if __name__ == "__main__":
    main()
