"""
name: "宜家商品降价监控"
cron: "0 0 9 * * *"
"""

import json
import re

import requests
from bs4 import BeautifulSoup

from common import Session, TaskContext

NAME = "宜家商品降价监控"
ENV_KEY = "IKEA_PRICE"
MOCK_CONFIG = '{"products": [{"id": "80613576", "lowest_price": null}]}'

IKEA_PRODUCT_URL_TEMPLATE = "https://www.ikea.cn/cn/zh/p/{product_id}/"
NUXT_WRAPPER_TYPES = {"ShallowReactive", "Reactive", "Ref", "ShallowRef"}
NUXT_EMPTY_TYPES = {"EmptyRef", "EmptyShallowRef"}
PRICE_TYPE_LABELS = {
    "FAM": "会员特惠",
    "NLP": "更低价格",
    "LTO": "限时特惠",
    "REG": "常规价",
}


def format_price(price: float) -> str:
    return f"¥{price:.2f}".rstrip("0").rstrip(".")


def normalize_product_id(raw_id: object) -> str | None:
    """规范化宜家货号（支持 80613576 / 806.135.76 / s09504691）。"""
    cleaned = re.sub(r"[\s.-]", "", str(raw_id or "")).lower()
    if re.fullmatch(r"s?\d{8}", cleaned):
        return cleaned
    return None


def decode_nuxt_data(raw_json: str) -> object:
    """反序列化 Nuxt 3 __NUXT_DATA__ (devalue) 数据结构。"""
    arr = json.loads(raw_json)
    if not isinstance(arr, list) or not arr:
        return {}

    memo: dict[int, object] = {}

    def resolve(idx: object) -> object:
        if not isinstance(idx, int) or idx < 0 or idx >= len(arr):
            return idx
        if idx in memo:
            return memo[idx]

        val = arr[idx]
        if isinstance(val, list):
            if len(val) == 2 and isinstance(val[0], str):
                tag = val[0]
                if tag in NUXT_WRAPPER_TYPES:
                    res = resolve(val[1])
                    memo[idx] = res
                    return res
                if tag in NUXT_EMPTY_TYPES:
                    memo[idx] = None
                    return None
                if tag in {"Date", "URL", "RegExp"}:
                    memo[idx] = val[1]
                    return val[1]
            out: list[object] = []
            memo[idx] = out
            out.extend(resolve(x) for x in val)
            return out

        if isinstance(val, dict):
            out_dict: dict[str, object] = {}
            memo[idx] = out_dict
            for k, v in val.items():
                out_dict[k] = resolve(v)
            return out_dict

        return val

    return resolve(0)


def extract_product_info(html: str, expected_id: str) -> dict | None:
    """从宜家中国商品页 HTML 中解析商品名称、现价、原价与促销信息。"""
    soup = BeautifulSoup(html, "html.parser")
    nuxt_script = soup.find("script", id="__NUXT_DATA__")
    if not nuxt_script or not nuxt_script.string:
        return None

    try:
        nuxt = decode_nuxt_data(nuxt_script.string)
    except ValueError:
        return None

    if not isinstance(nuxt, dict):
        return None

    data_map = nuxt.get("data")
    if not isinstance(data_map, dict):
        return None

    fallback_entry = None
    matched_entry = None

    for val in data_map.values():
        if not isinstance(val, dict):
            continue
        pid = val.get("productId")
        if not pid or ("price" not in val and "priceDisplay" not in val):
            continue

        if str(pid).lower() == expected_id.lower():
            matched_entry = val
            break
        if fallback_entry is None:
            fallback_entry = val

    entry = matched_entry or fallback_entry
    if not entry:
        return None

    price_obj = entry.get("price") if isinstance(entry.get("price"), dict) else {}
    price_display = entry.get("priceDisplay") if isinstance(entry.get("priceDisplay"), dict) else {}

    current_price = price_display.get("currentPrice")
    if current_price is None:
        current_price = price_obj.get("specialPrice")
    if current_price is None:
        current_price = price_obj.get("regularPrice")
    if current_price is None:
        return None

    regular_price = price_display.get("originalPrice") or price_obj.get("regularPrice") or current_price

    name_parts = [
        str(entry.get("name") or "").strip(),
        str(entry.get("type") or "").strip(),
        str(entry.get("designText") or "").strip(),
    ]
    full_name = " ".join(part for part in name_parts if part) or str(entry.get("productId"))

    price_type = str(price_obj.get("type") or "").upper()
    promo_desc = str(price_display.get("promotionDescription") or "").strip()

    return {
        "product_id": str(entry.get("productId") or expected_id),
        "name": full_name,
        "current_price": float(current_price),
        "regular_price": float(regular_price),
        "price_type": price_type,
        "price_type_label": PRICE_TYPE_LABELS.get(price_type, ""),
        "promo_desc": promo_desc,
    }


def main():
    ctx = TaskContext(ENV_KEY, NAME, MOCK_CONFIG)

    products = ctx.data.get("products")
    if not isinstance(products, list) or not products:
        print(f"{ENV_KEY} 中未配置 products 列表, 跳过")
        return

    session = Session(randomUA=False)
    session.headers.update(
        {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
    )

    alerts: list[str] = []
    state_changed = False

    for item in products:
        if not isinstance(item, dict):
            continue

        product_id = normalize_product_id(item.get("id"))
        if not product_id:
            print(f"跳过无效货号配置: {item}")
            continue

        url = IKEA_PRODUCT_URL_TEMPLATE.format(product_id=product_id)

        try:
            resp = session.get(url)
        except requests.RequestException as err:
            print(f"请求商品 {product_id} 异常: {err}")
            continue

        if resp.status_code != 200:
            print(f"请求商品 {product_id} 失败, 状态码: {resp.status_code}")
            continue

        info = extract_product_info(resp.text, expected_id=product_id)
        if not info:
            print(f"未能解析商品价格信息: {product_id}")
            continue

        name = info["name"]
        current_price = info["current_price"]
        regular_price = info["regular_price"]
        lowest_raw = item.get("lowest_price")
        lowest_price = float(lowest_raw) if lowest_raw is not None and lowest_raw != "" else None

        if item.get("name") != name:
            item["name"] = name
            state_changed = True

        should_alert = False
        reason = ""

        if lowest_price is None:
            # 首次监测：若当前处于促销降价直接提醒，否则静默记录最低价
            if current_price < regular_price:
                diff = regular_price - current_price
                should_alert = True
                reason = f"当前促销中，比原价 {format_price(regular_price)} 直降 {format_price(diff)}"
            else:
                print(f"[初始化] {name} ({product_id}): 当前价格 {format_price(current_price)}，已记录最低价")
            item["lowest_price"] = current_price
            state_changed = True
        elif current_price < lowest_price:
            diff = lowest_price - current_price
            should_alert = True
            reason = f"创新低！由历史最低 {format_price(lowest_price)} 降至 {format_price(current_price)} (降 {format_price(diff)})"
            item["lowest_price"] = current_price
            state_changed = True
        else:
            print(
                f"[未破最低价] {name} ({product_id}): 当前 {format_price(current_price)}, "
                f"历史最低 {format_price(lowest_price)}"
            )

        if should_alert:
            print(f"[降价提醒] {name} ({product_id}): {reason}")
            lines = [f"{name} ({product_id})"]
            price_line = f"现价: {format_price(current_price)}"
            if regular_price > current_price:
                price_line += f" (原价: {format_price(regular_price)})"
            if info["price_type_label"] and info["price_type"] != "REG":
                price_line += f" [{info['price_type_label']}]"
            lines.append(price_line)
            lines.append(f"变动: {reason}")
            if info["promo_desc"]:
                lines.append(info["promo_desc"])
            lines.append(url)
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
