"""Non-destructive idempotent staging seed for demo catalog and test users.

Only executes when invoked directly or when POL_AUTO_SEED_STAGING=true in a
non-production staging/test environment. Uses ON CONFLICT DO NOTHING / insert-if-
missing semantics so existing orders, baskets, and inventory reservations are
never modified or wiped.
"""
from __future__ import annotations

import json
import os
import uuid

from psycopg2.extras import RealDictCursor

from scripts.api.db import get_runtime_connection

NAMESPACE = uuid.UUID("b6a58a9a-0d0e-4f3a-8f5a-6d1c4a2e9f11")
VENDOR_PHONE = "+989123457000"
RETAILER_COUNT = 3
RETAILER_PHONE_PREFIX = "+989123456"

PRODUCTS = (
    ("POL-E2E-1001", "برنج دانا ۱۰ کیلوگرمی"),
    ("POL-E2E-1002", "روغن سرخ‌کردنی ۱٫۸ لیتری"),
    ("POL-E2E-1003", "ماکارونی رشته‌ای ۷۰۰ گرمی"),
)


def _uid(key: str) -> str:
    return str(uuid.uuid5(NAMESPACE, key))


def _row_id(cur, table: str, where: str, params: tuple) -> str | None:
    cur.execute(f"SELECT id FROM {table} WHERE {where} LIMIT 1;", params)
    row = cur.fetchone()
    return str(row["id"]) if row else None


def _ensure(
    cur,
    table: str,
    values: dict,
    *,
    lookup_col: str = "id",
    conflict_col: str = "id",
) -> str:
    lookup_val = values[lookup_col]
    existing = _row_id(cur, table, f"{lookup_col} = %s", (lookup_val,))
    if existing:
        return existing
    cols = ", ".join(values)
    placeholders = ", ".join(["%s"] * len(values))
    cur.execute(
        f"INSERT INTO {table} ({cols}) VALUES ({placeholders}) "
        f"ON CONFLICT ({conflict_col}) DO NOTHING;",
        tuple(values.values()),
    )
    resolved = _row_id(cur, table, f"{lookup_col} = %s", (lookup_val,))
    if resolved is None:
        raise RuntimeError(f"Failed to seed row in {table}: {values}")
    return resolved


def seed_staging() -> dict:
    """Insert baseline vendor, retailers, and products if missing."""
    conn = get_runtime_connection()
    summary: dict = {"vendor_phone": VENDOR_PHONE, "retailer_phones": [], "products": []}
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            brand_id = _ensure(
                cur,
                "brands",
                {"id": _uid("brand"), "name_fa": "برند آزمایشی پل", "slug": "pol-e2e-brand"},
                lookup_col="slug",
                conflict_col="slug",
            )
            category_id = _ensure(
                cur,
                "categories",
                {"id": _uid("category"), "name_fa": "کالای اساسی", "slug": "pol-e2e-category"},
                lookup_col="slug",
                conflict_col="slug",
            )
            subcategory_id = _ensure(
                cur,
                "subcategories",
                {
                    "id": _uid("subcategory"),
                    "category_id": category_id,
                    "name_fa": "خشکبار و نوشیدنی",
                    "slug": "pol-e2e-subcategory",
                },
                lookup_col="slug",
                conflict_col="slug",
            )

            vendor_user_id = _ensure(
                cur,
                "users",
                {
                    "id": _uid("vendor-user"),
                    "phone_number": VENDOR_PHONE,
                    "role": "VENDOR_OWNER",
                    "full_name": "بنکدار آزمایشی",
                },
                lookup_col="phone_number",
                conflict_col="phone_number",
            )
            vendor_org_id = _ensure(
                cur,
                "organizations",
                {
                    "id": _uid("vendor-org"),
                    "name": "بنکداری آزمایشی پل",
                    "org_type": "VENDOR",
                    "status": "ACTIVE",
                },
            )
            _ensure(
                cur,
                "organization_memberships",
                {
                    "id": _uid("vendor-membership"),
                    "organization_id": vendor_org_id,
                    "user_id": vendor_user_id,
                    "role": "VENDOR_OWNER",
                    "status": "ACTIVE",
                    "is_primary": True,
                },
            )
            vendor_id = _ensure(
                cur,
                "vendors",
                {
                    "id": _uid("vendor"),
                    "user_id": vendor_user_id,
                    "organization_id": vendor_org_id,
                    "business_name": "بنکداری آزمایشی پل",
                    "warehouse_address": "اهواز، شهرک بنکداران، فاز ۱",
                    "min_order_value_toman": 0,
                    "status": "ACTIVE",
                },
                lookup_col="user_id",
                conflict_col="id",
            )

            for sku, name in PRODUCTS:
                product_id = _ensure(
                    cur,
                    "products",
                    {
                        "id": _uid(f"product:{sku}"),
                        "master_sku": sku,
                        "canonical_name_fa": name,
                        "brand_id": brand_id,
                        "category_id": category_id,
                        "subcategory_id": subcategory_id,
                        "is_active": True,
                        "is_verified": True,
                    },
                    lookup_col="master_sku",
                    conflict_col="master_sku",
                )
                vendor_product_id = _ensure(
                    cur,
                    "vendor_products",
                    {
                        "id": _uid(f"vp:{sku}"),
                        "vendor_id": vendor_id,
                        "product_id": product_id,
                        "vendor_sku": f"E2E-{sku}",
                        "packaging_unit": "CARTON",
                        "pack_quantity": 12,
                        "listing_status": "ACTIVE",
                        "is_active": True,
                    },
                )
                if not _row_id(cur, "vendor_inventory", "vendor_product_id = %s", (vendor_product_id,)):
                    cur.execute(
                        """
                        INSERT INTO vendor_inventory
                            (id, vendor_product_id, inventory_unit, physical_quantity,
                             reserved_quantity, moq, freshness_status)
                        VALUES (%s, %s, 'CARTON', 500, 0, 1, 'FRESH')
                        ON CONFLICT DO NOTHING;
                        """,
                        (_uid(f"inv:{sku}"), vendor_product_id),
                    )
                if not _row_id(
                    cur,
                    "vendor_prices",
                    "vendor_product_id = %s AND is_current = TRUE",
                    (vendor_product_id,),
                ):
                    cur.execute(
                        """
                        INSERT INTO vendor_prices
                            (id, vendor_product_id, price_toman, is_current)
                        VALUES (%s, %s, 250000, TRUE)
                        ON CONFLICT DO NOTHING;
                        """,
                        (_uid(f"price:{sku}"), vendor_product_id),
                    )
                summary["products"].append(sku)

            for index in range(RETAILER_COUNT):
                phone = f"{RETAILER_PHONE_PREFIX}{index:03d}"
                user_id = _ensure(
                    cur,
                    "users",
                    {
                        "id": _uid(f"retailer-user:{index}"),
                        "phone_number": phone,
                        "role": "RETAILER_OWNER",
                        "full_name": f"خریدار آزمایشی {index:02d}",
                    },
                    lookup_col="phone_number",
                    conflict_col="phone_number",
                )
                org_id = _ensure(
                    cur,
                    "organizations",
                    {
                        "id": _uid(f"retailer-org:{index}"),
                        "name": f"فروشگاه آزمایشی {index:02d}",
                        "org_type": "RETAILER",
                        "status": "ACTIVE",
                    },
                )
                _ensure(
                    cur,
                    "organization_memberships",
                    {
                        "id": _uid(f"retailer-membership:{index}"),
                        "organization_id": org_id,
                        "user_id": user_id,
                        "role": "RETAILER_OWNER",
                        "status": "ACTIVE",
                        "is_primary": True,
                    },
                )
                _ensure(
                    cur,
                    "retailers",
                    {
                        "id": _uid(f"retailer:{index}"),
                        "user_id": user_id,
                        "organization_id": org_id,
                        "store_name": f"سوپرمارکت آزمایشی {index:02d}",
                        "city": "Ahvaz",
                        "neighborhood": "کیانپارس",
                        "address": f"اهواز، کیانپارس، فاز {index % 4 + 1}، پلاک {index + 1}",
                        "onboarding_status": "ACTIVE_SELF_SERVICE",
                    },
                    lookup_col="user_id",
                    conflict_col="id",
                )
                summary["retailer_phones"].append(phone)

            summary["demo_accounts"] = []

            # ---- Round demo accounts for each POL role -------------------
            demo_retailer_phone = "+989120001111"
            demo_retailer_uid = _ensure(
                cur,
                "users",
                {
                    "id": _uid("demo-user:RETAILER_OWNER"),
                    "phone_number": demo_retailer_phone,
                    "role": "RETAILER_OWNER",
                    "full_name": "خریدار دمو",
                },
                lookup_col="phone_number",
                conflict_col="phone_number",
            )
            demo_retailer_org = _ensure(
                cur,
                "organizations",
                {
                    "id": _uid("demo-org:RETAILER_OWNER"),
                    "name": "سوپرمارکت دمو پُل",
                    "org_type": "RETAILER",
                    "status": "ACTIVE",
                },
            )
            _ensure(
                cur,
                "organization_memberships",
                {
                    "id": _uid("demo-membership:RETAILER_OWNER"),
                    "organization_id": demo_retailer_org,
                    "user_id": demo_retailer_uid,
                    "role": "RETAILER_OWNER",
                    "status": "ACTIVE",
                    "is_primary": True,
                },
            )
            _ensure(
                cur,
                "retailers",
                {
                    "id": _uid("demo-retailer:RETAILER_OWNER"),
                    "user_id": demo_retailer_uid,
                    "organization_id": demo_retailer_org,
                    "store_name": "سوپرمارکت دمو پُل",
                    "city": "Ahvaz",
                    "neighborhood": "کیانپارس",
                    "address": "اهواز، کیانپارس، خیابان اصلی، پلاک ۱",
                    "onboarding_status": "ACTIVE_SELF_SERVICE",
                },
                lookup_col="user_id",
                conflict_col="id",
            )
            summary["demo_accounts"].append({"role": "RETAILER_OWNER", "phone": demo_retailer_phone})

            demo_vendor_phone = "+989120002222"
            demo_vendor_uid = _ensure(
                cur,
                "users",
                {
                    "id": _uid("demo-user:VENDOR_OWNER"),
                    "phone_number": demo_vendor_phone,
                    "role": "VENDOR_OWNER",
                    "full_name": "بنکدار دمو",
                },
                lookup_col="phone_number",
                conflict_col="phone_number",
            )
            demo_vendor_org = _ensure(
                cur,
                "organizations",
                {
                    "id": _uid("demo-org:VENDOR_OWNER"),
                    "name": "بنکداری دمو پُل",
                    "org_type": "VENDOR",
                    "status": "ACTIVE",
                },
            )
            _ensure(
                cur,
                "organization_memberships",
                {
                    "id": _uid("demo-membership:VENDOR_OWNER"),
                    "organization_id": demo_vendor_org,
                    "user_id": demo_vendor_uid,
                    "role": "VENDOR_OWNER",
                    "status": "ACTIVE",
                    "is_primary": True,
                },
            )
            demo_vendor_id = _ensure(
                cur,
                "vendors",
                {
                    "id": _uid("demo-vendor:VENDOR_OWNER"),
                    "user_id": demo_vendor_uid,
                    "organization_id": demo_vendor_org,
                    "business_name": "بنکداری دمو پُل",
                    "warehouse_address": "اهواز، شهرک بنکداران، فاز ۱، غرفه ۲",
                    "min_order_value_toman": 0,
                    "status": "ACTIVE",
                },
                lookup_col="user_id",
                conflict_col="id",
            )
            for sku, _name in PRODUCTS:
                product_id = _row_id(cur, "products", "master_sku = %s", (sku,))
                if not product_id:
                    continue
                demo_vp_id = _ensure(
                    cur,
                    "vendor_products",
                    {
                        "id": _uid(f"demo-vp:{sku}"),
                        "vendor_id": demo_vendor_id,
                        "product_id": product_id,
                        "vendor_sku": f"DEMO-{sku}",
                        "packaging_unit": "CARTON",
                        "pack_quantity": 12,
                        "listing_status": "ACTIVE",
                        "is_active": True,
                    },
                )
                if not _row_id(cur, "vendor_inventory", "vendor_product_id = %s", (demo_vp_id,)):
                    cur.execute(
                        """
                        INSERT INTO vendor_inventory
                            (id, vendor_product_id, inventory_unit, physical_quantity,
                             reserved_quantity, moq, freshness_status)
                        VALUES (%s, %s, 'CARTON', 300, 0, 1, 'FRESH')
                        ON CONFLICT DO NOTHING;
                        """,
                        (_uid(f"demo-inv:{sku}"), demo_vp_id),
                    )
                if not _row_id(
                    cur,
                    "vendor_prices",
                    "vendor_product_id = %s AND is_current = TRUE",
                    (demo_vp_id,),
                ):
                    cur.execute(
                        """
                        INSERT INTO vendor_prices
                            (id, vendor_product_id, price_toman, is_current)
                        VALUES (%s, %s, 245000, TRUE)
                        ON CONFLICT DO NOTHING;
                        """,
                        (_uid(f"demo-price:{sku}"), demo_vp_id),
                    )
            summary["demo_accounts"].append({"role": "VENDOR_OWNER", "phone": demo_vendor_phone})

            operator_org_id = _ensure(
                cur,
                "organizations",
                {
                    "id": _uid("demo-org:OPERATOR"),
                    "name": "تیم عملیات پُل",
                    "org_type": "OPERATOR",
                    "status": "ACTIVE",
                },
            )
            for role_name, phone_num, full_name in (
                ("FIELD_ACTIVATOR", "+989120003333", "بازاریاب میدانی دمو"),
                ("OPS_AGENT", "+989120004444", "اپراتور عملیات دمو"),
                ("ADMIN_SUPER", "+989120005555", "مدیر کل دمو"),
            ):
                op_uid = _ensure(
                    cur,
                    "users",
                    {
                        "id": _uid(f"demo-user:{role_name}"),
                        "phone_number": phone_num,
                        "role": role_name,
                        "full_name": full_name,
                    },
                    lookup_col="phone_number",
                    conflict_col="phone_number",
                )
                _ensure(
                    cur,
                    "organization_memberships",
                    {
                        "id": _uid(f"demo-membership:{role_name}"),
                        "organization_id": operator_org_id,
                        "user_id": op_uid,
                        "role": role_name,
                        "status": "ACTIVE",
                        "is_primary": True,
                    },
                )
                summary["demo_accounts"].append({"role": role_name, "phone": phone_num})

        conn.commit()
    finally:
        conn.close()
    return summary


def main() -> int:
    auto = os.getenv("POL_AUTO_SEED_STAGING", "").strip().lower() in {"1", "true", "yes"}
    env = os.getenv("ENVIRONMENT", "").strip().lower()
    if not auto:
        print("[SEED] skipped (POL_AUTO_SEED_STAGING is not enabled).", flush=True)
        return 0
    if env in {"prod", "production"}:
        raise RuntimeError("Refusing to auto-seed staging fixtures in production.")
    result = seed_staging()
    print(f"[SEED] complete: {json.dumps(result, ensure_ascii=True)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
