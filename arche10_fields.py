# -*- coding: utf-8 -*-
"""Arche10 field dictionary — shared rules with ARSYSplotLite.

Canonical names are Catalan (Arche10). Aliases cover EN / FR / ES / IT / DE.
Import maps file headers onto this schema; unknown columns stay as extras.
"""

from __future__ import annotations

import unicodedata

# Reference header order (Catalan Arche10 + optional PLOT extra).
ARCHETYPE_HEADER = (
    "id",
    "ID2",
    "data",
    "jaciment",
    "sector",
    "nivell",
    "ue",
    "quadre",
    "numero",
    "material",
    "categoria",
    "taxo",
    "cicle",
    "p1x",
    "p1y",
    "p1z",
    "p2x",
    "p2y",
    "p2z",
    "p3x",
    "p3y",
    "p3z",
    "orientacio",
    "G_orientacio",
    "pendent",
    "G_pendent",
    "llarg",
    "ample",
    "gruix",
    "observacions",
    "tipus",
    "lliure1",
    "lliure2",
    "lliure3",
)

OPTIONAL_PLOT_EXTRA = ("subnivell",)

COORD_FIELDS = frozenset(
    ("p1x", "p1y", "p1z", "p2x", "p2y", "p2z", "p3x", "p3y", "p3z")
)

CORE_ANGLE_FIELDS = frozenset(("G_orientacio", "G_pendent"))

# English labels for combo / help (canonical CA → EN).
ENGLISH_LABEL = {
    "id": "id",
    "ID2": "ID2",
    "data": "date",
    "jaciment": "site",
    "sector": "sector",
    "nivell": "level",
    "ue": "ue",
    "quadre": "square",
    "numero": "number",
    "material": "material",
    "categoria": "category",
    "taxo": "taxon",
    "cicle": "cycle",
    "p1x": "p1x",
    "p1y": "p1y",
    "p1z": "p1z",
    "p2x": "p2x",
    "p2y": "p2y",
    "p2z": "p2z",
    "p3x": "p3x",
    "p3y": "p3y",
    "p3z": "p3z",
    "orientacio": "orientation",
    "G_orientacio": "orientation",
    "pendent": "slope",
    "G_pendent": "slope",
    "llarg": "length",
    "ample": "width",
    "gruix": "thickness",
    "observacions": "observations",
    "tipus": "type",
    "lliure1": "free1",
    "lliure2": "free2",
    "lliure3": "free3",
    "subnivell": "sublevel",
}

# Alias token (normalized) → canonical name. Keep in sync with Lite arche10-fields.js.
_ALIAS_RAW = {
    "id": "id",
    "id2": "ID2",
    "data": "data",
    "date": "data",
    "fecha": "data",
    "datum": "data",
    "any": "data",
    "year": "data",
    "ano": "data",
    "annee": "data",
    "jaciment": "jaciment",
    "site": "jaciment",
    "gisement": "jaciment",
    "yacimiento": "jaciment",
    "sitio": "jaciment",
    "sito": "jaciment",
    "fundstelle": "jaciment",
    "standort": "jaciment",
    "sector": "sector",
    "secteur": "sector",
    "settore": "sector",
    "sektor": "sector",
    "nivell": "nivell",
    "level": "nivell",
    "niveau": "nivell",
    "nivel": "nivell",
    "livello": "nivell",
    "ebene": "nivell",
    "ue": "ue",
    "quadre": "quadre",
    "square": "quadre",
    "carre": "quadre",
    "cuadrado": "quadre",
    "cuadro": "quadre",
    "quadrato": "quadre",
    "quadrat": "quadre",
    "numero": "numero",
    "number": "numero",
    "nummer": "numero",
    "num": "numero",
    "material": "material",
    "materiale": "material",
    "materiau": "material",
    "categoria": "categoria",
    "category": "categoria",
    "categorie": "categoria",
    "kategorie": "categoria",
    "taxo": "taxo",
    "taxon": "taxo",
    "taxonomia": "taxo",
    "taxonomy": "taxo",
    "taxonomie": "taxo",
    "tassonomia": "taxo",
    "taxofauna": "taxo",
    "cicle": "cicle",
    "cycle": "cicle",
    "ciclo": "cicle",
    "zyklus": "cicle",
    "p1x": "p1x",
    "p1y": "p1y",
    "p1z": "p1z",
    "p2x": "p2x",
    "p2y": "p2y",
    "p2z": "p2z",
    "p3x": "p3x",
    "p3y": "p3y",
    "p3z": "p3z",
    "x1": "p1x",
    "y1": "p1y",
    "z1": "p1z",
    "x": "p1x",
    "y": "p1y",
    "z": "p1z",
    "east": "p1x",
    "easting": "p1x",
    "north": "p1y",
    "northing": "p1y",
    "elev": "p1z",
    "elevation": "p1z",
    "cota": "p1z",
    "x2": "p2x",
    "y2": "p2y",
    "z2": "p2z",
    "x3": "p3x",
    "y3": "p3y",
    "z3": "p3z",
    "orientacio": "orientacio",
    "orientation": "orientacio",
    "orient": "orientacio",
    "orientacion": "orientacio",
    "orientamento": "orientacio",
    "orientazione": "orientacio",
    "orientierung": "orientacio",
    "g_orientacio": "G_orientacio",
    "g_orientation": "G_orientacio",
    "g_orientacion": "G_orientacio",
    "g_orientazione": "G_orientacio",
    "g_orientierung": "G_orientacio",
    "pendent": "pendent",
    "slope": "pendent",
    "pente": "pendent",
    "pendiente": "pendent",
    "pendenza": "pendent",
    "neigung": "pendent",
    "g_pendent": "G_pendent",
    "g_slope": "G_pendent",
    "g_pente": "G_pendent",
    "g_pendiente": "G_pendent",
    "g_pendenza": "G_pendent",
    "g_neigung": "G_pendent",
    "llarg": "llarg",
    "length": "llarg",
    "longueur": "llarg",
    "largo": "llarg",
    "longitud": "llarg",
    "lunghezza": "llarg",
    "lange": "llarg",
    "laenge": "llarg",
    "long": "llarg",  # sample.csv / short EN
    "ample": "ample",
    "width": "ample",
    "largeur": "ample",
    "ancho": "ample",
    "anchura": "ample",
    "amplitud": "ample",
    "larghezza": "ample",
    "breite": "ample",
    "large": "ample",  # sample.csv / short EN (≠ length)
    "gruix": "gruix",
    "thickness": "gruix",
    "epaisseur": "gruix",
    "grosor": "gruix",
    "espesor": "gruix",
    "spessore": "gruix",
    "dicke": "gruix",
    "depth": "gruix",  # sample.csv object thickness (mm), not site depth
    "observacions": "observacions",
    "observations": "observacions",
    "observaciones": "observacions",
    "osservazioni": "observacions",
    "beobachtungen": "observacions",
    "tipus": "tipus",
    "type": "tipus",
    "tipo": "tipus",
    "typ": "tipus",
    "lliure1": "lliure1",
    "free1": "lliure1",
    "libre1": "lliure1",
    "libero1": "lliure1",
    "frei1": "lliure1",
    "freefield1": "lliure1",
    "camplliure1": "lliure1",
    "campolibre1": "lliure1",
    "lliure2": "lliure2",
    "free2": "lliure2",
    "libre2": "lliure2",
    "libero2": "lliure2",
    "frei2": "lliure2",
    "freefield2": "lliure2",
    "camplliure2": "lliure2",
    "campolibre2": "lliure2",
    "lliure3": "lliure3",
    "free3": "lliure3",
    "libre3": "lliure3",
    "libero3": "lliure3",
    "frei3": "lliure3",
    "freefield3": "lliure3",
    "camplliure3": "lliure3",
    "campolibre3": "lliure3",
    "subnivell": "subnivell",
    "sublevel": "subnivell",
    "sousniveau": "subnivell",
    "subnivel": "subnivell",
    "sottolivello": "subnivell",
    "subniveau": "subnivell",
    "unterebene": "subnivell",
}


def normalize_field_token(name):
    """Lowercase alphanumeric token (accents stripped)."""
    raw = str(name or "").strip().lower()
    if not raw:
        return ""
    decomp = unicodedata.normalize("NFD", raw)
    no_acc = "".join(ch for ch in decomp if unicodedata.category(ch) != "Mn")
    return "".join(ch for ch in no_acc if ch.isalnum())


def _build_alias_by_token():
    out = {}
    for alias, canon in _ALIAS_RAW.items():
        tok = normalize_field_token(alias)
        if tok:
            out[tok] = canon
    for canon in ARCHETYPE_HEADER + OPTIONAL_PLOT_EXTRA:
        tok = normalize_field_token(canon)
        if tok and tok not in out:
            out[tok] = canon
    return out


ALIAS_BY_TOKEN = _build_alias_by_token()

_KNOWN = frozenset(ARCHETYPE_HEADER + OPTIONAL_PLOT_EXTRA)


def is_known_canonical(name):
    return str(name or "") in _KNOWN


def canonicalize(name):
    """File header → Arche10 canonical name, or original trimmed string if unknown."""
    raw = str(name or "").strip()
    if not raw:
        return raw
    tok = normalize_field_token(raw)
    if tok and tok in ALIAS_BY_TOKEN:
        return ALIAS_BY_TOKEN[tok]
    return raw


def english_label(canonical_or_header):
    """English gloss for a canonical field, or None."""
    canon = canonicalize(canonical_or_header)
    if is_known_canonical(canon):
        return ENGLISH_LABEL.get(canon)
    return ENGLISH_LABEL.get(str(canonical_or_header or "").strip())


def combo_label(header):
    """Dropdown text: ``original (english)`` when the header resolves to Arche10."""
    raw = str(header or "").strip()
    if not raw:
        return raw
    canon = canonicalize(raw)
    en = ENGLISH_LABEL.get(canon) if is_known_canonical(canon) else None
    if not en:
        return raw
    if normalize_field_token(en) == normalize_field_token(raw):
        # File already uses the English form — show CA canonical when different.
        if normalize_field_token(canon) != normalize_field_token(raw):
            return "%s (%s)" % (raw, canon)
        return raw
    return "%s (%s)" % (raw, en)


def role_row_label(canonical, fallback=""):
    """Form row label: ``G_orientacio (orientation)``."""
    en = ENGLISH_LABEL.get(canonical) or fallback
    if en and normalize_field_token(en) != normalize_field_token(canonical):
        return "%s (%s)" % (canonical, en)
    return canonical or fallback


# Hint tuples for geometry auto-guess (first match wins).
X_HINTS = ("p1x", "x1", "x", "east", "easting")
Y_HINTS = ("p1y", "y1", "y", "north", "northing")
Z_HINTS = ("p1z", "z1", "z", "elev", "elevation", "cota")
P2X_HINTS = ("p2x", "x2")
P2Y_HINTS = ("p2y", "y2")
P2Z_HINTS = ("p2z", "z2")
P3X_HINTS = ("p3x", "x3")
P3Y_HINTS = ("p3y", "y3")
P3Z_HINTS = ("p3z", "z3")
G_HINTS = ("material", "grup", "group", "categoria", "nivell", "level", "tipus", "type")
G_ORIENT_HINTS = (
    "g_orientacio",
    "g_orientation",
    "g_orientacion",
    "g_orientazione",
    "g_orientierung",
)
G_PENDENT_HINTS = (
    "g_pendent",
    "g_slope",
    "g_pente",
    "g_pendiente",
    "g_pendenza",
    "g_neigung",
)


def guess_header(headers, hints):
    """Return the original header string matching the first hint, or ''."""
    if not headers:
        return ""
    tokens = [(h, normalize_field_token(h)) for h in headers]
    for hint in hints:
        want = normalize_field_token(hint)
        if not want:
            continue
        for h, tok in tokens:
            if tok == want:
                return h
    for hint in hints:
        want = normalize_field_token(hint)
        if len(want) < 2:
            continue
        for h, tok in tokens:
            if want in tok:
                return h
    return ""
