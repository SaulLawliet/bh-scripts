"""
name: "宜家商品降价监控"
cron: "0 0 9 * * *"
"""

import re

import requests

from common import Session, TaskContext

NAME = "宜家商品降价监控"
ENV_KEY = "IKEA_PRICE"
MOCK_CONFIG = '{"stores": ["网上商城", "沈阳商场"], "products": [{"id": "90608522", "lowest_price": null}]}'

API_BASE = "https://srv.app.ikea.cn"
STORES_API_URL = f"{API_BASE}/store/family/allWithSelected"
PRODUCTS_API_URL = f"{API_BASE}/content/products/includeShowStop"
PRODUCT_PAGE_TEMPLATE = "https://www.ikea.cn/cn/zh/p/{product_id}/"

ONLINE_STORE_CODE = "549"
ONLINE_STORE_NAME = "网上商城"
BATCH_SIZE = 30

PRICE_TYPE_LABELS = {
    "FAM": "会员特惠",
    "NLP": "更低价格",
    "LTO": "限时特惠",
    "PMP": "限时促销",
    "REG": "常规价",
}


def format_price(price: float) -> str:
    return f"¥{price:.2f}".rstrip("0").rstrip(".")


def normalize_product_id(raw_id: object) -> str | None:
    """规范化宜家货号为 8 位数字（支持 80613576 / 806.135.76 / s69600170）。"""
    cleaned = re.sub(r"[\s.-]", "", str(raw_id or "")).lower()
    if cleaned.startswith(("s", "v")):
        cleaned = cleaned[1:]
    if re.fullmatch(r"\d{8}", cleaned):
        return cleaned
    return None


def fetch_all_stores(session: Session) -> list[tuple[str, str]]:
    """获取宜家中国全部商场 (code, name) 列表。"""
    try:
        resp = session.get(STORES_API_URL)
        if resp.status_code != 200:
            print(f"获取商场列表失败, 状态码: {resp.status_code}")
            return [(ONLINE_STORE_CODE, ONLINE_STORE_NAME)]
        data = resp.json()
    except (requests.RequestException, ValueError) as err:
        print(f"获取商场列表异常: {err}")
        return [(ONLINE_STORE_CODE, ONLINE_STORE_NAME)]

    stores: list[tuple[str, str]] = []
    for group in data.get("stores", []):
        for store in group.get("stores", []):
            code = str(store.get("code") or "").strip()
            name = str(store.get("name") or "").strip()
            if code and name:
                stores.append((code, name))
    return stores or [(ONLINE_STORE_CODE, ONLINE_STORE_NAME)]


def resolve_stores(configured: list, all_stores: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """根据配置的商场名称或编码解析目标商场列表（支持简称匹配，自动去重）。"""
    if not configured:
        return [(ONLINE_STORE_CODE, ONLINE_STORE_NAME)]

    code_map = {code: name for code, name in all_stores}
    name_map = {name: code for code, name in all_stores}

    resolved: list[tuple[str, str]] = []
    seen_codes: set[str] = set()

    for raw in configured:
        key = str(raw or "").strip()
        if not key:
            continue

        matched: tuple[str, str] | None = None
        if key in code_map:
            matched = (key, code_map[key])
        elif key in name_map:
            matched = (name_map[key], key)
        elif key in {"线上", "网上", "官网"}:
            matched = (ONLINE_STORE_CODE, code_map.get(ONLINE_STORE_CODE, ONLINE_STORE_NAME))
        else:
            candidates = [(c, n) for c, n in all_stores if key in n]
            if len(candidates) == 1:
                matched = candidates[0]
            elif len(candidates) > 1:
                options = "、".join(f"{n}({c})" for c, n in candidates)
                print(f"商场名称 {key!r} 匹配到多个门店，请填写更精确的名称或编码: {options}")
            else:
                print(f"未找到匹配的宜家商场: {key!r}")

        if matched and matched[0] not in seen_codes:
            seen_codes.add(matched[0])
            resolved.append(matched)

    return resolved


def parse_product_entry(raw: dict) -> dict | None:
    """从 includeShowStop 接口返回项中提取规范化价格信息。"""
    price_obj = raw.get("price") if isinstance(raw.get("price"), dict) else {}
    price_display = raw.get("priceDisplay") if isinstance(raw.get("priceDisplay"), dict) else {}

    current_price = price_display.get("currentPrice")
    if current_price is None:
        current_price = price_obj.get("specialPrice")
    if current_price is None:
        current_price = price_obj.get("regularPrice")
    if current_price is None:
        return None

    regular_price = price_display.get("originalPrice") or price_obj.get("regularPrice") or current_price
    name_parts = [
        str(raw.get("name") or "").strip(),
        str(raw.get("productType") or "").strip(),
        str(raw.get("designText") or "").strip(),
    ]
    full_name = " ".join(part for part in name_parts if part) or str(raw.get("id") or "")
    price_type = str(price_obj.get("type") or "").upper()

    return {
        "id": str(raw.get("id") or ""),
        "item_type": str(raw.get("itemType") or "ART").upper(),
        "name": full_name,
        "current_price": float(current_price),
        "regular_price": float(regular_price),
        "price_type": price_type,
        "price_type_label": PRICE_TYPE_LABELS.get(price_type, ""),
        "promo_desc": str(price_display.get("promotionDescription") or "").strip(),
        "is_show_stop": bool(raw.get("isShowStop")),
    }


def fetch_store_products(session: Session, product_ids: list[str], store_code: str) -> dict[str, dict]:
    """按商场编码批量拉取商品价格。"""
    result: dict[str, dict] = {}
    for start in range(0, len(product_ids), BATCH_SIZE):
        batch = product_ids[start : start + BATCH_SIZE]
        try:
            resp = session.get(
                PRODUCTS_API_URL,
                params={"ids": ",".join(batch), "storeNo": store_code},
            )
            if resp.status_code != 200:
                print(f"查询商场 {store_code} 商品失败, 状态码: {resp.status_code}")
                continue
            items = resp.json()
        except (requests.RequestException, ValueError) as err:
            print(f"查询商场 {store_code} 商品异常: {err}")
            continue

        if not isinstance(items, list):
            continue

        for raw in items:
            if not isinstance(raw, dict):
                continue
            parsed = parse_product_entry(raw)
            if parsed and parsed["id"]:
                result[parsed["id"]] = parsed

    return result


def build_product_url(product_id: str, item_type: str) -> str:
    prefix = "s" if item_type == "SPR" else ""
    return PRODUCT_PAGE_TEMPLATE.format(product_id=f"{prefix}{product_id}")


def main():
    ctx = TaskContext(ENV_KEY, NAME, MOCK_CONFIG)

    products = ctx.data.get("products")
    if not isinstance(products, list) or not products:
        print(f"{ENV_KEY} 中未配置 products 列表, 跳过")
        return

    valid_items: list[tuple[dict, str]] = []
    unique_ids: list[str] = []
    seen_ids: set[str] = set()
    for item in products:
        if not isinstance(item, dict):
            continue
        pid = normalize_product_id(item.get("id"))
        if not pid:
            print(f"跳过无效货号配置: {item}")
            continue
        valid_items.append((item, pid))
        if pid not in seen_ids:
            seen_ids.add(pid)
            unique_ids.append(pid)

    if not unique_ids:
        print("没有有效的宜家商品货号, 跳过")
        return

    session = Session(randomUA=False)
    session.headers.update(
        {
            "Origin": "https://www.ikea.cn",
            "Referer": "https://www.ikea.cn/",
            "X-Client-Platform": "WEB",
            "X-Client-Lang": "zh",
        }
    )

    configured_stores = ctx.data.get("stores")
    if not isinstance(configured_stores, list):
        configured_stores = [configured_stores] if configured_stores else []

    all_stores = fetch_all_stores(session)
    target_stores = resolve_stores(configured_stores, all_stores)
    if not target_stores:
        print("未匹配到任何有效商场, 跳过")
        return

    print("监控商场: " + ", ".join(f"{name}({code})" for code, name in target_stores))

    store_products: dict[str, dict[str, dict]] = {}
    for code, _ in target_stores:
        store_products[code] = fetch_store_products(session, unique_ids, code)

    alerts: list[str] = []
    state_changed = False

    for item, pid in valid_items:
        entries: list[tuple[str, str, dict]] = []
        for code, store_name in target_stores:
            info = store_products.get(code, {}).get(pid)
            if info:
                entries.append((code, store_name, info))

        if not entries:
            print(f"未查询到商品价格信息: {pid}")
            continue

        min_price = min(info["current_price"] for _, _, info in entries)
        best_entries = [(c, sn, info) for c, sn, info in entries if info["current_price"] == min_price]
        rep_info = best_entries[0][2]
        name = rep_info["name"]
        regular_price = max(info["regular_price"] for _, _, info in entries)

        lowest_raw = item.get("lowest_price")
        lowest_price = float(lowest_raw) if lowest_raw is not None and lowest_raw != "" else None

        if item.get("name") != name:
            item["name"] = name
            state_changed = True

        store_summary = " / ".join(f"{sn} {format_price(info['current_price'])}" for _, sn, info in entries)
        should_alert = False
        reason = ""

        if lowest_price is None:
            if min_price < regular_price:
                diff = regular_price - min_price
                should_alert = True
                reason = f"当前促销中，比原价 {format_price(regular_price)} 直降 {format_price(diff)}"
            else:
                print(f"[初始化] {name} ({pid}): {store_summary}，已记录最低价 {format_price(min_price)}")
            item["lowest_price"] = min_price
            state_changed = True
        elif min_price < lowest_price:
            diff = lowest_price - min_price
            should_alert = True
            reason = f"创新低！由历史最低 {format_price(lowest_price)} 降至 {format_price(min_price)} (降 {format_price(diff)})"
            item["lowest_price"] = min_price
            state_changed = True
        else:
            print(f"[未破最低价] {name} ({pid}): {store_summary} (历史最低 {format_price(lowest_price)})")

        if should_alert:
            best_stores_text = "、".join(sn for _, sn, _ in best_entries)
            promo_label = next(
                (
                    info["price_type_label"]
                    for _, _, info in best_entries
                    if info["price_type"] != "REG" and info["price_type_label"]
                ),
                "",
            )
            promo_desc = next((info["promo_desc"] for _, _, info in best_entries if info["promo_desc"]), "")

            tag_parts = [best_stores_text]
            if promo_label:
                tag_parts.append(promo_label)

            print(f"[降价提醒] {name} ({pid}): {reason} | {store_summary}")
            lines = [f"{name} ({pid})"]
            price_line = f"最低现价: {format_price(min_price)}"
            if regular_price > min_price:
                price_line += f" (原价: {format_price(regular_price)})"
            price_line += f" [{' · '.join(tag_parts)}]"
            lines.append(price_line)
            lines.append(f"变动: {reason}")
            if len(entries) > 1:
                lines.append(f"各渠道价: {store_summary}")
            if promo_desc:
                lines.append(promo_desc)
            lines.append(build_product_url(pid, rep_info["item_type"]))
            alerts.append("\n".join(lines))

    if alerts:
        ctx.notify_and_save(f"{NAME}\n\n" + "\n\n".join(alerts))
    elif state_changed:
        ctx.save()
        print("无新低价提醒 (已同步更新商品记录)")
    else:
        print("所有商品均未低于历史最低价, 不通知")


if __name__ == "__main__":
    main()
