"""Vault Parser — Lee archivos del organismo ADAM OS y devuelve datos estructurados.

Mejoras:
  - Frontmatter YAML-like (multi-line, quoted strings)
  - Logging con errores específicos
  - _kv_patterns() evita duplicar regex
  - validate_path() para chequeo de existencia
  - ingresos() parsea SERVICIOS.md y COMBOS.md
  - Todas las funciones retornan estado graceful si el archivo no existe
"""

import re
import os
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

VAULT = Path("/home/adamcloud/adam-os-system")


# ─── HELPERS ────────────────────────────────────────────────────


def validate_path(*parts):
    """Retorna Path si el archivo existe, o None si no.

    Acepta segmentos de ruta que se unen con VAULT como base,
    o una ruta absoluta/relativa directa.
    """
    if not parts:
        return None
    candidate = Path(*parts)
    if not candidate.is_absolute():
        candidate = VAULT / candidate
    if candidate.exists() and candidate.is_file():
        return candidate
    logger.warning("validate_path: archivo no encontrado — %s", candidate)
    return None


def _fm(body):
    """Extrae frontmatter YAML-like con soporte para multi-linea y comillas.

    Devuelve (dict, resto_del_body). Soporta:
      - Claves simples: `key: value`
      - Valores con comillas simples/dobles
      - Valores multi-linea (indentados en línea siguiente)
      - Arrays YAML-like en una línea: `key: [a, b, c]`
      - Comentarios (#)
    """
    m = re.match(r"^---\s*\n(.+?)\n(?:---|\.\.\.)", body, re.DOTALL)
    if not m:
        return {}, body
    fm = {}
    raw_lines = m.group(1).split("\n")
    current_key = None
    current_val = []

    def _flush():
        nonlocal current_key, current_val
        if current_key is not None:
            raw = " ".join(current_val).strip()
            fm[current_key] = _parse_fm_value(raw)
            current_key = None
            current_val = []

    for line in raw_lines:
        # comentario
        if re.match(r"^\s*#", line):
            continue
        # nueva clave
        kv_match = re.match(r"^\s*([\w\-_]+)\s*:\s*(.*)", line)
        if kv_match:
            _flush()
            current_key = kv_match.group(1).strip()
            rest = kv_match.group(2).strip()
            if rest:
                current_val.append(rest)
            continue
        # línea de continuación (indentada o contenido adicional)
        if current_key is not None and line.strip():
            current_val.append(line.strip())
        elif current_key is not None and not line.strip():
            # línea vacía → fin del valor
            pass
    _flush()

    return fm, body[m.end() :].strip()


def _parse_fm_value(raw):
    """Interpreta un valor YAML-like: string, número, booleano o lista."""
    s = raw.strip()
    if not s:
        return ""
    # Listas: [item1, item2, ...]
    if s.startswith("[") and s.endswith("]"):
        items = []
        for part in re.findall(r"""'[^']*'|"[^"]*"|[^',]+""", s[1:-1]):
            item = part.strip().strip("'\"")
            if item:
                items.append(item)
        return items
    # Booleanos
    if s.lower() in ("true", "yes", "on"):
        return True
    if s.lower() in ("false", "no", "off"):
        return False
    # Números
    try:
        if "." in s:
            return float(s)
        return int(s)
    except ValueError:
        pass
    # Quitar comillas envolventes
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    return s


def _read(path):
    """Lee archivo de texto. Retorna string vacío si hay error.

    Maneja específicamente:
      - FileNotFoundError → warn
      - PermissionError → error
      - IsADirectoryError → error
      - UnicodeDecodeError → warn (intenta latin-1 fallback)
      - Cualquier otro IOError → error
    """
    p = Path(path)
    if not p.exists():
        logger.warning("_read: archivo no encontrado — %s", p)
        return ""
    try:
        with open(p, "r", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        logger.warning("_read: archivo no encontrado — %s", p)
        return ""
    except PermissionError:
        logger.error("_read: permiso denegado — %s", p)
        return ""
    except IsADirectoryError:
        logger.error("_read: es un directorio — %s", p)
        return ""
    except UnicodeDecodeError:
        logger.warning("_read: fallback latin-1 para — %s", p)
        try:
            with open(p, "r", encoding="latin-1") as f:
                return f.read()
        except Exception:
            return ""
    except OSError as e:
        logger.error("_read: error de E/S en %s — %s", p, e)
        return ""
    except Exception as e:
        logger.error("_read: error inesperado en %s — %s", p, e)
        return ""


def _cell(text):
    """Extrae contenido dentro de backticks o bold."""
    m = re.search(r"`([^`]+)`", text)
    if m:
        return m.group(1)
    m = re.search(r"\*\*([^*]+)\*\*", text)
    if m:
        return m.group(1)
    return text.strip()


def _kv_patterns():
    """Retorna dict de patrones regex para extraer key→value del body Markdown.

    Cada entrada: nombre -> (regex_str, grupo, transform_fn_opcional)
    El helper _kv(key, pattern_name, body) aplica el patrón.
    """
    return {
        # **Key:** `value`  o  **Key:** value
        "colon_backtick": (r"\*\*%s:\*\*\s*`?([^`\n]+)`?", lambda m: m.group(1).strip()),
        # **Key** | `value`
        "pipe_backtick": (r"\*\*%s\*\*\s*[|`]\s*`([^`]+)`", lambda m: m.group(1)),
        # **Key:** value (sin backticks)
        "colon_plain": (r"\*\*%s:\*\*\s*([^\n]+)", lambda m: m.group(1).strip()),
        # **Último pulso:** `value`  (u otras variantes de "último")
        "ultimo_pulso": (r"\*\*Últim[oa]\s*(?:pulso|latido|actualizaci[óo]n):\*\*\s*`?([^`\n]+)`?", lambda m: m.group(1).strip()),
    }


def _kv(key, body, pattern="colon_backtick"):
    """Extrae un valor del body usando un patrón registrado en _kv_patterns().

    Si el patrón contiene ``%s`` se reemplaza con ``key`` escapada.
    Si no (ej: ``ultimo_pulso`` ya es una expresión completa), se usa tal cual.
    """
    patterns = _kv_patterns()
    if pattern not in patterns:
        return None
    regex_str, extractor = patterns[pattern]
    if "%s" in regex_str:
        full_regex = regex_str % re.escape(key)
    else:
        full_regex = regex_str
    m = re.search(full_regex, body)
    if m:
        return extractor(m)
    return None


def _safe_extract(pattern, body, group=1, default=""):
    """Aplica re.search con safe default."""
    m = re.search(pattern, body)
    return m.group(group).strip() if m else default


def _parse_table_rows(body, start_marker=None, columns=3):
    """Parsea filas de tabla Markdown genérica.

    Cada fila: | col1 | col2 | col3 |
    Retorna lista de tuplas con `columns` elementos.
    """
    rows = []
    lines = body.split("\n")
    started = False
    for line in lines:
        if start_marker and start_marker in line:
            started = True
            continue
        if started and line.strip().startswith("|"):
            # Saltar separador |---|---|
            if re.match(r"^\|[\s\-:]+\|", line):
                continue
            parts = [p.strip() for p in line.split("|") if p.strip()]
            if len(parts) >= columns:
                rows.append(tuple(parts[:columns]))
    return rows


# ─── SERVIDORES / COMBOS PARSER ────────────────────────────────


def _parse_servicios(path):
    """Parsea SERVICIOS.md y retorna lista de servicios estructurados.

    Formato esperado:
      ## N️⃣ Name
      **Desde:** $X CLP | **Entrega:** Y
      Descripción...
      **Incluye:** ...
      **Departamentos involucrados:** ...
    """
    raw = _read(path)
    if not raw:
        return []
    _, body = _fm(raw)

    services = []
    # Cada servicio comienza con ## y un emoji-número
    sections = re.split(r"\n(?=## \d+\uFE0F?\u20E3? )", body)
    for sec in sections:
        sec = sec.strip()
        if not sec:
            continue
        # Extraer nombre
        name_m = re.search(r"## \d+\uFE0F?\u20E3? (.+)", sec)
        if not name_m:
            continue
        name = name_m.group(1).strip()

        # Desde / Entrega (también maneja **Setup:** como delivery time)
        price = ""
        delivery_time = ""
        price_m = re.search(
            r"\*\*Desde:\*\*\s*([^|\n]+?)(?:\s*CLP)?(?:\s*\|\s*\*\*(?:Entrega|Setup):\*\*\s*(.+?))?(?:\s*\n|$)",
            sec,
        )
        if price_m:
            price = price_m.group(1).strip()
            if price_m.group(2):
                delivery_time = price_m.group(2).strip()

        # Descripción: texto entre la línea de precio y el siguiente **Incluye:**
        desc = ""
        desc_m = re.search(
            r"\*\*Desde:\*\*[^\n]*\n\n(.+?)\n\n\*\*Incluye:\*\*",
            sec,
            re.DOTALL,
        )
        if desc_m:
            desc = desc_m.group(1).strip()

        # Incluye
        includes = ""
        inc_m = re.search(r"\*\*Incluye:\*\*\s*(.+?)(?:\n\n|\*\*Departamentos)", sec, re.DOTALL)
        if inc_m:
            includes = inc_m.group(1).strip()

        # Departamentos involucrados
        departments = []
        dep_m = re.search(r"\*\*Departamentos involucrados:\*\*\s*(.+)", sec)
        if dep_m:
            raw_deps = dep_m.group(1).strip()
            departments = [d.strip().strip("[]") for d in re.findall(r"\[\[([^\]]+)\]\]", raw_deps)]

        services.append({
            "name": name,
            "price": price,
            "delivery_time": delivery_time,
            "description": desc,
            "includes": includes,
            "departments": departments,
        })
    return services


def _parse_combos(path):
    """Parsea COMBOS.md y retorna lista de combos estructurados.

    Formato esperado:
      ## 🚀 Name — $XXX.XXX
      Línea de servicios
      (blank)
      Descripción...
      (blank)
      ---
    """
    raw = _read(path)
    if not raw:
        return []
    _, body = _fm(raw)

    combos = []
    # Split por secciones ## (pero ignorar el header principal #)
    sections = re.split(r"\n(?=## (?![⚡]))", body)
    for sec in sections:
        sec = sec.strip()
        if not sec or sec.startswith("# "):
            continue

        # Header: ## 🚀 Name — $XXX.XXX
        header_m = re.search(r"##\s*(.+?)\s*[—–-]\s*\$\s*([\d\.]+)\s*$", sec, re.MULTILINE)
        if not header_m:
            # try without price
            header_m = re.search(r"##\s*(.+?)\s*$", sec, re.MULTILINE)
            if not header_m:
                continue
            name = header_m.group(1).strip().lstrip("\U0001f680\U0001f4c8\U0001f3c6\U0001f4aa\U0001f48e\u2b50\U0001f31f\U0001f525").strip()
            price = ""
        else:
            name = header_m.group(1).strip().lstrip("\U0001f680\U0001f4c8\U0001f3c6\U0001f4aa\U0001f48e\u2b50\U0001f31f\U0001f525").strip()
            price = "$" + header_m.group(2)

        # El cuerpo: todo después del header hasta --- o fin
        body_sec = sec.split("\n", 1)[1] if "\n" in sec else ""
        # Tomar desde después del header hasta ---
        body_sec = body_sec.split("---")[0].strip() if "---" in body_sec else body_sec.strip()

        # Dividir cuerpo en líneas: primera línea = servicios, resto = descripción
        lines = [l.strip() for l in body_sec.split("\n") if l.strip()]
        servicios_line = lines[0] if lines else ""
        desc_lines = lines[1:] if len(lines) > 1 else []

        # Servicios incluidos
        services_included = []
        # wikilinks [[SERVICIOS|Name]]
        for wl in re.findall(r"\[\[SERVICIOS\|([^\]]+)\]\]", servicios_line):
            services_included.append(wl.strip())
        if not services_included:
            # wikilinks directos
            for wl in re.findall(r"\[\[([^\]]+)\]\]", servicios_line):
                services_included.append(wl.strip())
        if not services_included:
            # texto plano: dividir por +, comas, etc.
            for part in re.split(r"\s*\+\s*|,\s*", servicios_line):
                part = part.strip()
                if part and not part.startswith("Ideal para"):
                    services_included.append(part)

        desc = "\n".join(desc_lines) if desc_lines else servicios_line

        combos.append({
            "name": name,
            "price": price,
            "description": desc,
            "services_included": services_included,
        })
    return combos


# ─── ENDPOINTS ─────────────────────────────────────────────────


def estado_vivo():
    """ESTADO_VIVO.md — pulso central del organismo."""
    raw = _read(VAULT / "sistema" / "ESTADO_VIVO.md")
    if not raw:
        return _empty_state("ESTADO_VIVO.md")
    fm, body = _fm(raw)

    # Health value like "97/100"
    def health_val(key):
        v = _kv(key, body, "pipe_backtick")
        if v and "/" in v:
            try:
                return int(v.split("/")[0])
            except ValueError:
                return 0
        if v and v.isdigit():
            return int(v)
        return 0

    # Órganos desde tabla
    organs = []
    for row in re.findall(r"\|\s*([^|]+?)\s*\|\s*`([^`]+)`\s*\|\s*`([^`]+)`", body):
        organs.append({
            "name": row[0].strip().replace("**", ""),
            "status": row[1],
            "last_beat": row[2],
        })

    threat_a = re.search(r"Activas\s*\|\s*`(\d+)`", body)
    threat_c = re.search(r"Cr[íi]ticas\s*\|\s*`(\d+)`", body)

    # Últimos eventos y decisiones con safe defaults
    last_events = []
    events_section = body.split("## 📡 Últimos Eventos")[-1].split("##")[0] if "## 📡 Últimos Eventos" in body else ""
    if events_section:
        last_events = [
            re.sub(r"\s+", " ", e.strip())
            for e in re.findall(r"^- (.+)", events_section)
            if e.strip()
        ]

    last_decisions = []
    decisions_section = body.split("## 💬 Últimas Decisiones")[-1].split("##")[0] if "## 💬 Últimas Decisiones" in body else ""
    if decisions_section:
        last_decisions = [
            e.strip() for e in re.findall(r"^- (.+)", decisions_section)
            if e.strip()
        ]

    return {
        "source": "ESTADO_VIVO.md",
        "updated": fm.get("ultima_actualizacion", ""),
        "health": health_val("Salud"),
        "mode": (_kv("Modo", body, "pipe_backtick") or "normal").strip("`"),
        "tasks_active": int(_kv("Tareas activas", body, "pipe_backtick") or 0),
        "tokens_estimated": int(_kv("Tokens estimados", body, "pipe_backtick") or 0),
        "context_depth": int(_kv("Profundidad contexto", body, "pipe_backtick") or 0),
        "last_beat": _kv("Último latido", body, "pipe_backtick") or "",
        "threats": {
            "active": int(threat_a.group(1)) if threat_a else 0,
            "critical": int(threat_c.group(1)) if threat_c else 0,
        },
        "organs": organs,
        "last_events": last_events,
        "last_decisions": last_decisions,
    }


def corazon():
    """CORAZON.md — estado del heart policy engine."""
    raw = _read(VAULT / "sistema" / "CORAZON.md")
    if not raw:
        return _empty_state("CORAZON.md")
    fm, body = _fm(raw)

    return {
        "source": "CORAZON.md",
        "updated": fm.get("ultima_actualizacion", ""),
        "status": fm.get("estado", "activo"),
        "purpose": fm.get("propósito", ""),
        "cycle": fm.get("ciclo", ""),
        "last_pulse": _kv("Último pulso", body) or "",
        "health": _kv("Health", body) or "",
        "invariants": int(_kv("Invariantes", body) or 0),
        "preferences": int(_kv("Preferencias", body) or 0),
        "contextual": int(_kv("Contextuales", body) or 0),
        "decision": _kv("Decisión", body) or "",
    }


def autonomico():
    """AUTONOMICO.md — sistema nervioso autónomo."""
    raw = _read(VAULT / "sistema" / "AUTONOMICO.md")
    if not raw:
        return _empty_state("AUTONOMICO.md")
    fm, body = _fm(raw)

    health_raw = _kv("Health", body)
    health = 0
    if health_raw and "/" in health_raw:
        try:
            health = int(health_raw.split("/")[0])
        except ValueError:
            pass
    elif health_raw and health_raw.isdigit():
        health = int(health_raw)

    return {
        "source": "AUTONOMICO.md",
        "updated": fm.get("ultima_actualizacion", ""),
        "status": fm.get("estado", "activo"),
        "purpose": fm.get("propósito", ""),
        "cycle": fm.get("ciclo", ""),
        "last_pulse": _kv("Último pulso", body) or "",
        "health": health,
        "violations": int(_kv("Violaciones", body) or 0),
        "corrections": int(_kv("Correcciones", body) or 0),
        "mode": _kv("Modo", body) or "",
        "threats_active": int(_kv("Amenazas activas", body) or 0),
    }


def alma_sistema():
    """ALMA_SISTEMA.md — aprendizajes y recomendaciones."""
    raw = _read(VAULT / "sistema" / "ALMA_SISTEMA.md")
    if not raw:
        return _empty_state("ALMA_SISTEMA.md")
    fm, body = _fm(raw)

    criticas = []
    for line in body.split("\n"):
        if "[" in line and "]" in line:
            m = re.search(r"\[(\d+)\]\s*(.+)", line)
            if m:
                criticas.append({"id": int(m.group(1)), "desc": m.group(2).strip()})

    return {
        "source": "ALMA_SISTEMA.md",
        "updated": fm.get("ultima_actualizacion", ""),
        "status": fm.get("estado", "activo"),
        "last_pulse": _kv("Último pulso", body) or "",
        "total_recs": int(_kv("Total recomendaciones", body) or 0),
        "pendientes": int(_kv("Pendientes", body) or 0),
        "aplicadas": int(_kv("Aplicadas", body) or 0),
        "requieren_aprobacion": int(_kv("Requieren aprobación", body) or 0),
        "auto_aplicadas": int(_kv("Auto-aplicadas este ciclo", body) or 0),
        "criticas_pendientes": criticas,
        "last_insight": _kv("Insight", body) or "",
        "last_reflexion": _kv("Última reflexión", body) or "",
        "last_consenso": _kv("Último consenso", body) or "",
    }


def eventos():
    """EVENTOS.md — flujo de eventos del dispatcher."""
    raw = _read(VAULT / "sistema" / "EVENTOS.md")
    if not raw:
        return _empty_state("EVENTOS.md")
    fm, body = _fm(raw)

    return {
        "source": "EVENTOS.md",
        "updated": fm.get("ultima_actualizacion", ""),
        "status": fm.get("estado", "activo"),
        "last_pulse": _safe_extract(
            r"\*\*Último pulso:\*\*\s*`?([^`\n]+)`?", body
        ),
        "purpose": fm.get("propósito", ""),
    }


def suenos():
    """SUENOS.md — consolidación nocturna."""
    raw = _read(VAULT / "sistema" / "SUENOS.md")
    if not raw:
        return _empty_state("SUENOS.md")
    fm, body = _fm(raw)

    return {
        "source": "SUENOS.md",
        "updated": fm.get("ultima_actualizacion", ""),
        "status": "idle" if "pendiente" in body.lower() else "consolidated",
        "purpose": fm.get("propósito", ""),
        "cycle": fm.get("ciclo", ""),
    }


def organos():
    """Lista completa de todos los órganos del sistema."""
    sistema_path = VAULT / "sistema"
    if not sistema_path.exists():
        logger.warning("organos: directorio sistema no encontrado — %s", sistema_path)
        return []

    files = sorted(sistema_path.glob("*.md"))
    organs = []

    for f in files:
        raw = _read(f)
        if not raw:
            organs.append({
                "id": f.stem.lower(),
                "name": f.stem,
                "file": f.name,
                "type": "",
                "status": "unknown",
                "purpose": "",
                "cycle": "",
                "last_pulse": "",
                "health": None,
                "inputs": [],
                "outputs": [],
            })
            continue

        fm, body = _fm(raw)
        name = fm.get("nombre", f.stem)
        status = fm.get("estado", "")

        last_pulse = _kv("Último pulso", body, "ultimo_pulso") or ""
        if not last_pulse:
            last_pulse = _kv("Último latido", body, "ultimo_pulso") or ""
        if not last_pulse:
            last_pulse = _kv("Última actualización", body, "ultimo_pulso") or ""

        # Health del organismo si aplica
        health = None
        hm = re.search(r"\*\*Health[::\s]*\*\*\s*`?(\d+/?\d*)`?", body)
        if hm:
            health = hm.group(1)

        organs.append({
            "id": f.stem.lower(),
            "name": name,
            "file": f.name,
            "type": fm.get("tipo", ""),
            "status": status,
            "purpose": fm.get("propósito", ""),
            "cycle": fm.get("ciclo", ""),
            "last_pulse": last_pulse,
            "health": health,
            "inputs": [],
            "outputs": [],
        })

    return organs


def senales():
    """FLUJO.md — señales entre órganos, como conexiones del grafo."""
    raw = _read(VAULT / "sistema" / "FLUJO.md")
    if not raw:
        return []
    _, body = _fm(raw)

    signals = []
    in_table = False
    for line in body.split("\n"):
        if "| Señal |" in line:
            in_table = True
            continue
        if in_table and line.strip().startswith("|") and "→" in line:
            parts = [p.strip() for p in line.split("|") if p.strip()]
            if len(parts) >= 3:
                signals.append({
                    "signal": parts[0],
                    "type": parts[1] if len(parts) > 1 else "",
                    "flow": parts[2] if len(parts) > 2 else "",
                    "format": parts[3] if len(parts) > 3 else "",
                })

    return signals


def procesos():
    """Información sobre los crons/procesos activos."""
    crons_dir = VAULT / "crons"
    processes = []

    if not crons_dir.exists():
        logger.warning("procesos: directorio crons no encontrado — %s", crons_dir)
        return processes

    for f in sorted(crons_dir.glob("*.sh")):
        raw = _read(f)
        name = f.stem

        freq = ""
        fm = re.search(r"#\s*(cada\s+\d+\s*(?:min|hora|seg)|c/\d+[mh]|diario|3am)", raw, re.IGNORECASE)
        if fm:
            freq = fm.group(1).lower()

        processes.append({
            "name": name,
            "script": f.name,
            "frequency": freq,
            "status": "unknown",
            "last_run": None,
        })

    return processes


def fabricas():
    """Estado de las fábricas: AdamGráfica + MIDI SOFT."""
    adam_raw = _read(VAULT / "adamgrafica" / "ADAMGRAFICA.md")
    if adam_raw:
        adam_fm, adam_body = _fm(adam_raw)
    else:
        adam_fm, adam_body = {}, ""

    agentes_adam = 0
    am = re.search(r"(\d+)\s*agentes?", adam_body, re.IGNORECASE)
    if am:
        agentes_adam = int(am.group(1))

    midi_raw = _read(VAULT / "midisoft" / "PIPELINE.md")
    if midi_raw:
        midi_fm, midi_body = _fm(midi_raw)
    else:
        midi_fm, midi_body = {}, ""

    midi_agents_dir = VAULT / "midisoft" / "agentes"
    agentes_midi = len(list(midi_agents_dir.glob("*.md"))) if midi_agents_dir.exists() else 0

    return {
        "adamgrafica": {
            "status": adam_fm.get("estado", "activo"),
            "alias": adam_fm.get("alias", "Agencia Digital 95% IA"),
            "departments": 8,
            "agents": agentes_adam or 24,
            "services": 5,
            "year": adam_fm.get("ano", "2026"),
        },
        "midisoft": {
            "status": midi_fm.get("estado", "activo"),
            "phases": int(midi_fm.get("fases", 7)),
            "agents": agentes_midi or 16,
            "departments": 10,
        },
    }


def ingresos():
    """Datos de ingresos del sistema desde SERVICIOS.md y COMBOS.md.

    INGRESOS.md es solo un stub organizativo. Los datos reales
    están en adamgrafica/SERVICIOS.md y adamgrafica/COMBOS.md.
    """
    raw = _read(VAULT / "sistema" / "INGRESOS.md")
    fm, body = _fm(raw) if raw else ({}, "")

    servicios_path = VAULT / "adamgrafica" / "SERVICIOS.md"
    combos_path = VAULT / "adamgrafica" / "COMBOS.md"

    servicios = _parse_servicios(servicios_path) if servicios_path.exists() else []
    combos = _parse_combos(combos_path) if combos_path.exists() else []

    return {
        "source": "SERVICIOS.md + COMBOS.md",
        "status": fm.get("estado", "activo"),
        "description": body.strip() if body else "Ingresos desde catalogo de servicios y combos",
        "services": servicios,
        "combos": combos,
    }


# ─── INTERNAL HELPERS ──────────────────────────────────────────


def _empty_state(source):
    """Retorna un estado vacío/graceful cuando un archivo no existe."""
    return {
        "source": source,
        "error": True,
        "message": f"Archivo no encontrado: {source}",
    }


# ─── COMPLETE STATE ────────────────────────────────────────────


def full_state():
    """Ensambla el estado completo del sistema."""
    import time
    ev = estado_vivo()
    return {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
        "timezone": "America/Santiago",
        "system": {
            "health": ev.get("health", 0),
            "mode": ev.get("mode", "normal"),
            "tasks_active": ev.get("tasks_active", 0),
            "tokens_estimated": ev.get("tokens_estimated", 0),
            "context_depth": ev.get("context_depth", 0),
            "last_beat": ev.get("last_beat", ""),
            "threats": ev.get("threats", {"active": 0, "critical": 0}),
        },
        "organs": organos(),
        "signals": senales(),
        "processes": procesos(),
        "factories": fabricas(),
        "events": ev.get("last_events", []),
        "last_decisions": ev.get("last_decisions", []),
        "alma": alma_sistema(),
        "corazon": corazon(),
        "autonomico": autonomico(),
        "suenos": suenos(),
        "ingresos": ingresos(),
    }
