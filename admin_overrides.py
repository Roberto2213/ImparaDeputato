"""Modifiche manuali dell'amministratore, conservate a parte rispetto ai dati della Camera.

Ogni modifica è salvata per deputato e per campo come {"value": nuovo, "base": valore dei dati
ufficiali al momento della modifica}. Dopo un aggiornamento dei dati:
  - se il dato ufficiale è ancora quello di partenza (base), la modifica viene riapplicata;
  - se è cambiato, la Camera ha aggiornato il campo: la modifica è superata e viene scartata.
"""
from __future__ import annotations

import json
import os
from typing import Optional

FIELDS = ("cognome", "nome", "name", "gender", "group", "simple_group",
          "status", "seat", "committees", "constituency", "photo_url")
ND = "N/D"


def load(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(path: str, overrides: dict) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(overrides, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, path)


def record(overrides: dict, before: list[dict], after: list[dict]) -> bool:
    """Registra le differenze tra due elenchi di deputati. True se qualcosa è cambiato."""
    old = {d["id"]: d for d in before}
    changed = False
    for dep in after:
        prev = old.get(dep["id"])
        if prev is None:
            continue
        for field in FIELDS:
            if prev.get(field) == dep.get(field):
                continue
            entry = overrides.setdefault(dep["id"], {"name": dep.get("name", ""), "fields": {}})
            entry["name"] = dep.get("name", entry.get("name", ""))
            fields = entry["fields"]
            base = fields[field]["base"] if field in fields else prev.get(field)
            if dep.get(field) == base:  # riportato al dato ufficiale: la modifica non serve più
                fields.pop(field, None)
            else:
                fields[field] = {"value": dep.get(field), "base": base}
            changed = True
        if dep["id"] in overrides and not overrides[dep["id"]]["fields"]:
            del overrides[dep["id"]]
    return changed


def apply(deputies: list[dict], overrides: dict, prune: bool = False) -> tuple[int, list[str]]:
    """Applica le modifiche ai deputati (in place).

    Con prune=True scarta (e restituisce) quelle superate dai nuovi dati ufficiali.
    Restituisce (campi applicati, descrizioni degli scarti).
    """
    by_id = {d["id"]: d for d in deputies}
    applied, dropped = 0, []
    for dep_id, entry in list(overrides.items()):
        dep = by_id.get(dep_id)
        if dep is None:
            continue
        for field, change in list(entry["fields"].items()):
            if prune and dep.get(field) != change["base"]:
                dropped.append(f"{dep.get('name', dep_id)} ({field})")
                del entry["fields"][field]
                continue
            dep[field] = change["value"]
            applied += 1
        if not entry["fields"]:
            del overrides[dep_id]
    _fix_seats(deputies, overrides)
    return applied, dropped


def _fix_seats(deputies: list[dict], overrides: dict) -> None:
    """Un seggio ha un solo occupante: chi ha il seggio scelto dall'amministratore lo tiene."""
    for dep_id, entry in overrides.items():
        seat = entry["fields"].get("seat", {}).get("value")
        if seat and seat != ND:
            for other in deputies:
                if other["id"] != dep_id and other.get("seat") == seat:
                    other["seat"] = ND
    for dep in deputies:
        if dep.get("status") == "cessato":
            dep["seat"] = ND
