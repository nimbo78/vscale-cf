#!/usr/bin/env python3
"""
Миграция DNS-записей из Vscale (Vscale) в Cloudflare.

Режимы:
  --export-only  Только выгрузить записи из Vscale в JSON
  --compare      Сравнить записи Vscale и Cloudflare (по умолчанию)
  --sync         Сравнить и добавить недостающие записи в Cloudflare
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

# ─── Токены (из переменных окружения) ─────────────────────────────────────────
VSCALE_TOKEN = os.environ.get("VSCALE_TOKEN", "")
CLOUDFLARE_TOKEN = os.environ.get("CLOUDFLARE_TOKEN", "")

# ─── Типы записей, которые всегда пропускаем ─────────────────────────────────
SKIP_TYPES = {"SOA"}


# =============================================================================
#  Vscale/Vscale Client (VDS API v1)
# =============================================================================
class VscaleClient:
    BASE = "https://api.vscale.io/v1"

    def __init__(self, token: str):
        self.session = requests.Session()
        self.session.headers["X-Token"] = token

    def list_domains(self) -> list[dict]:
        resp = self.session.get(f"{self.BASE}/domains/")
        resp.raise_for_status()
        return resp.json()

    def list_records(self, domain_id: int) -> list[dict]:
        resp = self.session.get(f"{self.BASE}/domains/{domain_id}/records/")
        resp.raise_for_status()
        return resp.json()

    def export_all(self) -> dict:
        domains = self.list_domains()
        result = {}
        for d in domains:
            name = d["name"]
            domain_id = d["id"]
            print(f"  Vscale: выгружаю {name} (id={domain_id})...")
            records = self.list_records(domain_id)
            result[name] = {
                "domain_info": d,
                "records": records,
            }
            print(f"    -> {len(records)} записей")
        return result


# =============================================================================
#  Cloudflare Client
# =============================================================================
class CloudflareClient:
    BASE = "https://api.cloudflare.com/client/v4"

    def __init__(self, token: str):
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {token}"
        self.session.headers["Content-Type"] = "application/json"

    def find_zone_id(self, domain: str) -> str | None:
        resp = self.session.get(f"{self.BASE}/zones", params={"name": domain})
        resp.raise_for_status()
        data = resp.json()
        if data["result"]:
            return data["result"][0]["id"]
        return None

    def list_records(self, zone_id: str) -> list[dict]:
        records = []
        page = 1
        while True:
            resp = self.session.get(
                f"{self.BASE}/zones/{zone_id}/dns_records",
                params={"per_page": 100, "page": page},
            )
            resp.raise_for_status()
            data = resp.json()
            records.extend(data["result"])
            info = data.get("result_info", {})
            total_pages = info.get("total_pages", 1)
            if page >= total_pages:
                break
            page += 1
        return records

    def create_record(self, zone_id: str, record: dict) -> dict:
        resp = self.session.post(
            f"{self.BASE}/zones/{zone_id}/dns_records",
            json=record,
        )
        return resp.json()


# =============================================================================
#  Трансформация записей Vscale → Cloudflare
# =============================================================================
def normalize_name(name: str, domain: str) -> str:
    """Убирает trailing dot, приводит к нижнему регистру."""
    name = name.rstrip(".").lower()
    domain = domain.rstrip(".").lower()
    return name


def transform_record(rec: dict, domain: str) -> dict | None:
    """Преобразует запись Vscale в формат Cloudflare API."""
    rtype = rec.get("type", "").upper()

    if rtype in SKIP_TYPES:
        return None

    name = normalize_name(rec.get("name", domain), domain)
    content = rec.get("content", "")
    ttl = rec.get("ttl", 3600)

    # NS на apex — пропускаем (Cloudflare управляет сам)
    if rtype == "NS" and (name == domain.rstrip(".").lower() or name == ""):
        return None

    cf_record = {
        "type": rtype,
        "name": name,
        "ttl": ttl,
        "proxied": False,
    }

    if rtype in ("A", "AAAA", "CNAME", "NS", "TXT"):
        cf_record["content"] = content.strip('"')  # TXT может быть в кавычках

    elif rtype == "MX":
        # Vscale API: priority отдельным полем, content = "mail.example.com"
        if "priority" in rec:
            cf_record["priority"] = int(rec["priority"])
            cf_record["content"] = content.rstrip(".")
        else:
            # Fallback: "10 mail.example.com."
            parts = content.split(None, 1)
            if len(parts) == 2:
                cf_record["priority"] = int(parts[0])
                cf_record["content"] = parts[1].rstrip(".")
            else:
                cf_record["content"] = content.rstrip(".")

    elif rtype == "SRV":
        # Vscale API: priority, weight, port, target — отдельные поля
        # name для SRV: _service._proto.name
        srv_name_parts = name.split(".", 2)
        service = srv_name_parts[0] if len(srv_name_parts) > 0 else ""
        proto = srv_name_parts[1] if len(srv_name_parts) > 1 else ""
        srv_target_name = srv_name_parts[2] if len(srv_name_parts) > 2 else domain

        cf_record["data"] = {
            "service": service,
            "proto": proto,
            "name": srv_target_name,
            "priority": int(rec.get("priority", 0)),
            "weight": int(rec.get("weight", 0)),
            "port": int(rec.get("port", 0)),
            "target": rec.get("target", content).rstrip("."),
        }
        cf_record.pop("content", None)

    elif rtype == "CAA":
        # Vscale: "flags tag value"  e.g. "0 issue letsencrypt.org"
        parts = content.split(None, 2)
        if len(parts) >= 3:
            cf_record["data"] = {
                "flags": int(parts[0]),
                "tag": parts[1],
                "value": parts[2].strip('"'),
            }
            cf_record.pop("content", None)
        else:
            cf_record["content"] = content

    elif rtype == "SSHFP":
        # Vscale: "algorithm fp_type fingerprint"
        parts = content.split(None, 2)
        if len(parts) >= 3:
            cf_record["data"] = {
                "algorithm": int(parts[0]),
                "type": int(parts[1]),
                "fingerprint": parts[2],
            }
            cf_record.pop("content", None)
        else:
            cf_record["content"] = content

    elif rtype == "ALIAS":
        # Cloudflare использует CNAME flattening на apex
        cf_record["type"] = "CNAME"
        cf_record["content"] = content.rstrip(".")

    else:
        cf_record["content"] = content

    return cf_record


# =============================================================================
#  Сравнение записей
# =============================================================================

def compare_records(
    sel_records: list[dict], cf_records: list[dict], domain: str
) -> dict:
    """Сравнивает записи Vscale и Cloudflare."""
    # Трансформируем записи Vscale
    sel_transformed = []
    for r in sel_records:
        tr = transform_record(r, domain)
        if tr:
            sel_transformed.append((r, tr))

    def get_content(rec: dict) -> str:
        if "content" in rec and rec["content"]:
            return rec["content"].strip('"').lower().rstrip(".")
        if "data" in rec and rec["data"]:
            return json.dumps(rec["data"], sort_keys=True).lower()
        return ""

    # Индекс CF-записей по (type, name, content) — каждая запись отдельно
    cf_keys: set[str] = set()
    cf_by_type_name_keys: set[str] = set()
    for cr in cf_records:
        rtype = cr["type"]
        name = cr["name"].lower().rstrip(".")
        content = get_content(cr)
        cf_keys.add(f"{rtype}|{name}|{content}")
        cf_by_type_name_keys.add(f"{rtype}|{name}")

    matched = []
    missing_in_cf = []
    sel_keys: set[str] = set()

    for _, tr in sel_transformed:
        rtype = tr.get("type", "")
        name = tr.get("name", "").lower().rstrip(".")
        sel_content = get_content(tr)
        full_key = f"{rtype}|{name}|{sel_content}"
        sel_keys.add(f"{rtype}|{name}")

        if full_key in cf_keys:
            # Найти TTL из CF для отображения
            cf_ttl = None
            for cr in cf_records:
                if (cr["type"] == rtype
                        and cr["name"].lower().rstrip(".") == name
                        and get_content(cr) == sel_content):
                    cf_ttl = cr.get("ttl")
                    break
            matched.append({
                "type": rtype,
                "name": name,
                "content": sel_content,
                "ttl_sel": tr.get("ttl"),
                "ttl_cf": cf_ttl,
            })
        else:
            missing_in_cf.append(tr)

    # Записи только в CF (нет соответствия по type+name в Vscale)
    only_in_cf = []
    for cr in cf_records:
        rtype = cr["type"]
        name = cr["name"].lower().rstrip(".")
        key = f"{rtype}|{name}"
        if key not in sel_keys and rtype not in SKIP_TYPES:
            only_in_cf.append({
                "type": rtype,
                "name": cr["name"],
                "content": get_content(cr),
                "ttl": cr.get("ttl"),
            })

    return {
        "matched": matched,
        "missing_in_cf": missing_in_cf,
        "only_in_cf": only_in_cf,
    }


# =============================================================================
#  Вывод результатов
# =============================================================================
def print_comparison(domain: str, result: dict):
    """Выводит таблицу сравнения."""
    print(f"\n{'=' * 70}")
    print(f"  Домен: {domain}")
    print("=" * 70)

    for item in result["matched"]:
        ttl_note = ""
        if item["ttl_sel"] != item["ttl_cf"]:
            ttl_note = f" (TTL: {item['ttl_sel']} vs {item['ttl_cf']})"
        content_display = item["content"][:40]
        print(
            f"  [OK]  {item['type']:<6} {item['name']:<35} -> {content_display}{ttl_note}"
        )

    for item in result["missing_in_cf"]:
        content = item.get("content", json.dumps(item.get("data", ""), sort_keys=True))
        print(f"  [++]  {item['type']:<6} {item['name']:<35} -> {content[:40]}")

    for item in result["only_in_cf"]:
        print(
            f"  [CF]  {item['type']:<6} {item['name']:<35} -> {item['content'][:40]}"
        )

    print("-" * 70)
    print(
        f"  Итого: {len(result['matched'])} совпадают, "
        f"{len(result['missing_in_cf'])} отсутствуют в CF, "
        f"{len(result['only_in_cf'])} только в CF"
    )
    print()


# =============================================================================
#  Main
# =============================================================================
def main():
    parser = argparse.ArgumentParser(description="Миграция DNS: Vscale -> Cloudflare")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--export-only",
        action="store_true",
        help="Только выгрузить записи из Vscale в JSON",
    )
    mode.add_argument(
        "--compare",
        action="store_true",
        help="Сравнить записи (по умолчанию)",
    )
    mode.add_argument(
        "--sync",
        action="store_true",
        help="Сравнить и добавить недостающие в Cloudflare",
    )
    parser.add_argument(
        "--yes", "-y",
        action="store_true",
        help="Не спрашивать подтверждение при --sync",
    )
    args = parser.parse_args()

    # Проверка токенов
    if not VSCALE_TOKEN:
        print("ОШИБКА: не задана переменная VSCALE_TOKEN")
        sys.exit(1)
    if not args.export_only and not CLOUDFLARE_TOKEN:
        print("ОШИБКА: не задана переменная CLOUDFLARE_TOKEN")
        sys.exit(1)

    # По умолчанию — compare
    if not args.export_only and not args.sync:
        args.compare = True

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    # ── Экспорт из Vscale ──────────────────────────────────────────────
    print("\n[1] Выгрузка записей из Vscale...")
    sel = VscaleClient(VSCALE_TOKEN)
    try:
        sel_data = sel.export_all()
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 401:
            print("ОШИБКА: Vscale токен невалиден или истёк.")
            sys.exit(1)
        raise

    if not sel_data:
        print("Не найдено ни одного домена в Vscale.")
        sys.exit(0)

    # Сохраняем бэкап: backup/<domain>/vscale_<timestamp>.json
    for domain_name, domain_data in sel_data.items():
        backup_dir = Path("backup") / domain_name
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_file = backup_dir / f"vscale_{timestamp}.json"
        with open(backup_file, "w", encoding="utf-8") as f:
            json.dump(domain_data, f, ensure_ascii=False, indent=2)
        print(f"  Бэкап сохранён: {backup_file}")

    if args.export_only:
        print("\nГотово! Записи выгружены в JSON.")
        return

    # ── Сравнение с Cloudflare ───────────────────────────────────────────
    print("\n[2] Получение записей из Cloudflare...")
    cf = CloudflareClient(CLOUDFLARE_TOKEN)

    all_results: dict[str, dict] = {}

    for domain, domain_data in sel_data.items():
        zone_id = cf.find_zone_id(domain)
        if not zone_id:
            print(f"  Cloudflare: домен {domain} НЕ НАЙДЕН (пропускаю)")
            continue

        print(f"  Cloudflare: {domain} (zone_id: {zone_id})")
        cf_records = cf.list_records(zone_id)
        print(f"    -> {len(cf_records)} записей в CF")

        # Сохраняем текущее состояние CF: backup/<domain>/cloudflare_<timestamp>.json
        backup_dir = Path("backup") / domain
        backup_dir.mkdir(parents=True, exist_ok=True)
        cf_backup_file = backup_dir / f"cloudflare_{timestamp}.json"
        with open(cf_backup_file, "w", encoding="utf-8") as f:
            json.dump(cf_records, f, ensure_ascii=False, indent=2)

        result = compare_records(domain_data["records"], cf_records, domain)
        all_results[domain] = {"result": result, "zone_id": zone_id}

        print_comparison(domain, result)

    if not args.sync:
        print("Режим --compare. Для синхронизации запустите с --sync")
        return

    # ── Синхронизация ────────────────────────────────────────────────────
    print("\n[3] Синхронизация...")
    total_missing = sum(
        len(r["result"]["missing_in_cf"]) for r in all_results.values()
    )

    if total_missing == 0:
        print("Все записи уже синхронизированы!")
        return

    print(f"Будет добавлено {total_missing} записей в Cloudflare.")
    if not args.yes:
        confirm = input("Продолжить? (yes/no): ").strip().lower()
        if confirm not in ("yes", "y", "да", "д"):
            print("Отменено.")
            return

    for domain, data in all_results.items():
        zone_id = data["zone_id"]
        missing = data["result"]["missing_in_cf"]

        if not missing:
            continue

        print(f"\n  Домен: {domain}")
        for rec in missing:
            content_display = rec.get(
                "content", json.dumps(rec.get("data", ""))
            )[:50]
            print(f"    Добавляю {rec['type']:<6} {rec['name']:<30} -> {content_display}")

            resp = cf.create_record(zone_id, rec)
            if resp.get("success"):
                print(f"      -> OK")
            else:
                errors = resp.get("errors", [])
                err_msg = errors[0].get("message", "Unknown") if errors else "Unknown"
                print(f"      -> ОШИБКА: {err_msg}")

            time.sleep(0.5)  # rate limiting

    print("\nСинхронизация завершена!")


if __name__ == "__main__":
    main()
