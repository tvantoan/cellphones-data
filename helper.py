from typing import Any, Dict, List, Optional
from playwright.async_api import async_playwright
import asyncio
import json
import logging
import re
from datetime import datetime
from collections import deque


async def extract_item_from_page(crawler, page, url: str) -> Dict[str, Any]:
    res: Dict[str, Any] = {
        "url": url,
        "name": None,
        "base_price": None,
        "sale_price": None,
        "version": [],
        "colors": [],
        "images": [],
        "specs": [],
        "warranty": [],
        # "promotions": [],
        "description": None,
        "comments": [],
    }
    # NAME
    name = await crawler.get_text(
        page.locator(".box-product-name > h1"), field_name="name"
    )
    if name:
        res["name"] = name
    # PRICE
    base_price = await crawler.get_text(
        page.locator(".box-product-price del.base-price"), field_name="base_price"
    )
    if base_price:
        res["base_price"] = base_price

    sale_price = await crawler.get_text(
        page.locator(".box-product-price .sale-price"), field_name="sale_price"
    )
    if sale_price:
        res["sale_price"] = sale_price
    # VARIANCES
    res["version"] = await crawler.get_all_texts(
        page.locator(".list-linked a.item-linked strong"), field_name="versions"
    )

    color_nodes = page.locator("li.item-variant")
    count_colors = await crawler.count(color_nodes, "colors")
    for i in range(count_colors):
        opt = color_nodes.nth(i)
        color = await crawler.get_text(
            opt.locator("strong.item-variant-name"), field_name=f"colors[{i}].color"
        )
        price = await crawler.get_text(
            opt.locator("span.item-variant-price"), field_name=f"colors[{i}].price"
        )
        if color:
            res["colors"].append({"color": color, "price": price})
    # IMAGES
    main_image_container = page.locator("#v2Gallery").locator("img")
    main_img_src = await crawler.get_attribute(
        main_image_container, "src", "main_image"
    )
    if main_img_src:
        res["images"].append(main_img_src)
    gallery = page.locator(".box-gallery a.spotlight img")
    gallery_len = await crawler.count(gallery, "images")
    for i in range(gallery_len):
        img = gallery.nth(i)
        src = await crawler.get_attribute(img, "src", f"images[{i}].src")
        if not src:
            src = await crawler.get_attribute(
                img, "data-src", f"images[{i}].data-src"
            ) or await crawler.get_attribute(img, "data-lazy", f"images[{i}].data-lazy")
        if src:
            res["images"].append(src)
    # SPECS
    spec_rows = page.locator("tr.technical-content-item")
    spec_count = await crawler.count(spec_rows, "specs")
    for i in range(spec_count):
        row = spec_rows.nth(i)
        tds = row.locator("td")
        td_count = await crawler.count(tds, f"specs[{i}].tds")
        if td_count >= 2:
            key = await crawler.get_text(tds.nth(0), field_name=f"specs[{i}].key")
            value = (
                await tds.nth(1)
                .locator("p")
                .evaluate(
                    """
                        (el) => {
                        return el.innerHTML
                            .replace(/<br\\s*\\/?>/gi, '\\n')
                            .replace(/<[^>]+>/g, '')   // bỏ tag còn lại nếu muốn
                            .trim();
                        }
                        """
                )
            )
            if key:
                res["specs"].append({"name": key, "value": value})
    # WARRANTY
    warranty_nodes = page.locator(".item-warranty-info")
    w_count = await crawler.count(warranty_nodes, "warranty")
    for i in range(w_count):
        h = await crawler.get_all_texts(
            warranty_nodes.nth(i), field_name=f"warranty[{i}]"
        )
        if h:
            res["warranty"].append(h)

    # DESC
    desc = None
    try:
        desc = await page.locator("#cpsContent").evaluate(
            """
            (el) => {
            const clone = el.cloneNode(true);

            const unwanted = [
                clone.querySelector(".table-content"),
                clone.querySelector(".cps-block-content_btn-showmore"),
                clone.querySelector("svg")
            ];

            unwanted
                .filter(Boolean)
                .forEach(node => node.remove());

            return clone.innerHTML;
            }
            """
        )
    except Exception as e:
        crawler.log_error("extract_description", "extract_item_from_page", e)
    if desc:
        res["description"] = desc
    # COMMENTS
    comment_rows = page.locator(".item-comment__box-cmt")
    c_count = await crawler.count(comment_rows, "comments")
    for i in range(c_count):
        section = comment_rows.nth(i)
        comment: Dict[str, Any] = {"name": None, "content": None, "reply": []}
        comment["name"] = await crawler.get_text(
            section.locator(">.box-cmt__box-info>.box-info>p.box-info__name"),
            field_name=f"comments[{i}].name",
        )
        content_nodes = section.locator(".box-cmt__box-question .content p")
        for k in range(await crawler.count(content_nodes, f"comments[{i}].content")):
            text = await crawler.get_text(
                content_nodes.nth(k), field_name=f"comments[{i}].content[{k}]"
            )
            if text:
                comment["content"] = (
                    text if not comment["content"] else comment["content"] + "\n" + text
                )
        reply_rows = section.locator(
            ">.item-comment__box-rep-comment .item-rep-comment"
        )
        r_count = await crawler.count(reply_rows, f"comments[{i}].replies")
        for j in range(r_count):
            reply_sec = reply_rows.nth(j)
            reply: Dict[str, Any] = {"name": None, "content": None}
            reply["name"] = await crawler.get_text(
                reply_sec.locator(">.box-cmt__box-info p.box-info__name"),
                field_name=f"comments[{i}].replies[{j}].name",
            )
            texts = await crawler.get_all_texts(
                reply_sec.locator(">.box-cmt__box-question .content"),
                field_name=f"comments[{i}].replies[{j}].content",
            )
            if texts:
                reply["content"] = "\n".join(texts)
            comment["reply"].append(reply)
        res["comments"].append(comment)

    return res


async def extract_breadcrumbs(crawler, page):
    breadcrumbs = []
    breadcrumb_elements = page.locator("div.block-breadcrumbs li")
    bc_count = await crawler.count(breadcrumb_elements, "breadcrumb_items")

    for i in range(bc_count):
        item = breadcrumb_elements.nth(i)

        name = await crawler.get_text(
            item.locator("a.button__breadcrumb-item"), "breadcrumb_category"
        )

        if not name:
            name = await crawler.get_text(item.locator("p"), "breadcrumb_category")

        if name:
            name = name.capitalize()
            if (
                name == "Trang chủ"
                or name == "Đồ gia dụng"
                or name == "Nhà thông minh"
                or name == "Chăm sóc sức khỏe - làm đẹp"
            ):
                continue
            breadcrumbs.append(name.capitalize())

    return breadcrumbs


async def extract_product_links(crawler, page):
    product_links = []
    link_items = page.locator(".product__link.button__link")

    links_count = await link_items.count()

    for i in range(links_count):
        item = link_items.nth(i)
        href = await crawler.get_attribute(item, "href", "product_link")
        if href:
            product_links.append(href)

    return product_links


async def assignCategory(crawler, page, start_url: str) -> Dict[str, set]:
    category_data = {}
    visited = set()
    queue = deque([start_url])

    while queue:
        url = queue.popleft()
        if url in visited:
            continue

        nav_ok = await crawler.navigate_with_retry(page, url)
        if not nav_ok:
            continue

        visited.add(url)
        await click_show_more(page)

        breadcrumbs = await extract_breadcrumbs(crawler, page)
        product_links = await extract_product_links(crawler, page)

        logging.info(
            f"Visited: {url} | Breadcrumbs: {breadcrumbs} | Product Links: {len(product_links)}"
        )
        for link in product_links:
            if link not in category_data or len(breadcrumbs) > len(category_data[link]):
                category_data[link] = breadcrumbs.copy()

        category_items = page.locator(
            ".categories-content-wrapper .item-categories-outer a"
        )
        cat_count = await category_items.count()

        for i in range(cat_count):
            href = await crawler.get_attribute(
                category_items.nth(i), "href", "category_href"
            )
            if href and href not in visited:
                queue.append(href)

    with open("category_breadcrumbs_data.jsonl", "a", encoding="utf-8") as f:
        for k, v in category_data.items():
            record = {"url": k, "breadcrumbs": list(v)}
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return category_data


async def click_show_more(page):
    await page.wait_for_timeout(1000)
    show_more_button = page.locator("a.button.btn-show-more.button__show-more-product")
    try:
        await show_more_button.wait_for(state="visible", timeout=5000)
        for i in range(100):
            await show_more_button.click()
            if await show_more_button.is_hidden():
                break
    except:
        pass
