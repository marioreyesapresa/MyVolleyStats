"""Agregación de estadísticas para informes en vivo y post-partido.

Rendimiento
-----------
Todas las funciones de este módulo parten de una única consulta a BD por
partido (`_get_match_rows`), cacheada en la propia instancia de `Partido`
mientras dure la petición. El resto de cálculos (por set, por jugadora, por
zona, por rotación...) se hacen en memoria sobre esa lista de filas.

Esto evita el patrón N+1 que tenía la versión anterior (una `.count()` por
cada combinación de set × jugadora × fundamento × calidad), que en un
partido de varios sets podía disparar miles de consultas y bloquear la
generación del informe completo, especialmente contra una BD remota
(Neon) con latencia de red por consulta.
"""

from collections import defaultdict

from stats_app.models import Jugadora, RegistroEstadistica, RotacionSet

FUNDAMENTOS = ['SAQUE', 'RECEPCION', 'COLOCACION', 'ATAQUE', 'BLOQUEO', 'DEFENSA']
FUNDAMENTOS_SCOUT = ['SAQUE', 'RECEPCION', 'COLOCACION', 'ATAQUE', 'BLOQUEO', 'DEFENSA']

_ACCIONES_PUNTO_LOCAL = {'SAQUE', 'ATAQUE', 'BLOQUEO'}
_ROTACIONES_CAMPOS = [
    'pos1_id', 'pos2_id', 'pos3_id', 'pos4_id', 'pos5_id', 'pos6_id',
    'libero1_id', 'libero2_id',
]


# ── Carga y caché de datos por partido ───────────────────────────────────
# Todo lo que sigue evita re-consultar la BD dentro de la misma petición:
# el objeto `partido` vive durante toda la generación del informe y todas
# las funciones de este módulo reciben la misma instancia, así que cachear
# en un atributo del propio objeto es seguro y no requiere tocar las firmas
# públicas (usadas también directamente en tests).

def _get_match_rows(partido):
    cached = getattr(partido, '_reporting_rows_cache', None)
    if cached is not None:
        return cached
    rows = list(
        RegistroEstadistica.objects.filter(partido=partido)
        .order_by('id')
        .values('id', 'set_numero', 'jugadora_id', 'accion', 'calidad', 'tipo_fase', 'rotacion_num', 'zona', 'zona_destino')
    )
    partido._reporting_rows_cache = rows
    return rows


def _rows_by_set(partido):
    cached = getattr(partido, '_reporting_rows_by_set_cache', None)
    if cached is not None:
        return cached
    grouped = defaultdict(list)
    for r in _get_match_rows(partido):
        grouped[r['set_numero']].append(r)
    partido._reporting_rows_by_set_cache = grouped
    return grouped


def _rows_for(partido, set_num):
    """Filas del partido, de un set concreto o de todos si `set_num` es None."""
    if set_num is None:
        return _get_match_rows(partido)
    return _rows_by_set(partido).get(int(set_num), [])


def _rotaciones_por_set(partido):
    cached = getattr(partido, '_reporting_rotaciones_cache', None)
    if cached is not None:
        return cached
    grouped = defaultdict(list)
    for rot in RotacionSet.objects.filter(partido=partido):
        grouped[rot.set_numero].append(rot)
    partido._reporting_rotaciones_cache = grouped
    return grouped


def _jugadoras_map(partido):
    """Todas las jugadoras que aparecen en el partido (acciones o rotaciones),
    indexadas por id, en una única consulta reutilizada para todos los sets.
    """
    cached = getattr(partido, '_reporting_jugadoras_cache', None)
    if cached is not None:
        return cached
    ids = {r['jugadora_id'] for r in _get_match_rows(partido) if r['jugadora_id'] is not None}
    for rots in _rotaciones_por_set(partido).values():
        for rot in rots:
            for field in _ROTACIONES_CAMPOS:
                val = getattr(rot, field)
                if val:
                    ids.add(val)
    mapa = {j.id: j for j in Jugadora.objects.filter(id__in=ids)}
    partido._reporting_jugadoras_cache = mapa
    return mapa


def invalidar_cache_reporting(partido):
    """Limpia la caché de reporting de la instancia (por si se reutiliza tras
    escribir nuevos registros con el mismo objeto `partido` en memoria)."""
    for attr in (
        '_reporting_rows_cache', '_reporting_rows_by_set_cache',
        '_reporting_rotaciones_cache', '_reporting_jugadoras_cache',
    ):
        if hasattr(partido, attr):
            delattr(partido, attr)


# ── Cálculos base sobre filas en memoria ─────────────────────────────────

def _es_punto_local(r):
    if r['accion'] == 'AJUSTE_MARCADOR':
        return False
    return (r['accion'] in _ACCIONES_PUNTO_LOCAL and r['calidad'] == '++') or r['accion'] == 'ERROR_RIVAL'


def _es_punto_rival(r):
    if r['accion'] == 'AJUSTE_MARCADOR':
        return False
    return r['accion'] in ('PUNTO_RIVAL', 'RED') or r['calidad'] == '--'


def _delta_ajuste_marcador(r):
    """(delta_local, delta_rival) para un registro de ajuste manual."""
    if r['accion'] != 'AJUSTE_MARCADOR':
        return 0, 0
    c = r.get('calidad') or ''
    if c == '++':
        return 1, 0
    if c == '+':
        return -1, 0
    if c == '--':
        return 0, 1
    if c == '-':
        return 0, -1
    return 0, 0


def calc_set_score(partido, set_num):
    rows = _rows_for(partido, set_num)
    local = rival = 0
    for r in rows:
        dl, dr = _delta_ajuste_marcador(r)
        if dl or dr:
            local += dl
            rival += dr
            continue
        if _es_punto_local(r):
            local += 1
        elif _es_punto_rival(r):
            rival += 1
    return max(0, local), max(0, rival)


def limite_puntos_segun_sets(partido, sets_local, sets_rival):
    """Tope del set que se está jugando, según los sets ya cerrados.

    El set a 15 (o el que tenga configurado el partido) solo es el decisivo:
    cuando ambos van a un set de ganar (2-2 si se gana a 3). El número que
    pone la pizarra no basta: anotar en el botón 5 con el partido 1-1 sigue
    siendo un set normal, a 25.
    """
    umbral = int(partido.sets_para_ganar or 3) - 1
    if sets_local == umbral and sets_rival == umbral:
        return partido.puntos_set_decisivo
    return partido.puntos_por_set


def _set_esta_cerrado(p_local, p_rival, limit):
    return (p_local >= limit or p_rival >= limit) and abs(p_local - p_rival) >= 2


def count_sets_won(partido):
    """Sets ganados por cada equipo según marcadores cerrados en BD."""
    sets_local = sets_rival = 0
    for s in sorted(_rows_by_set(partido).keys()):
        p_l, p_r = calc_set_score(partido, s)
        limit = limite_puntos_segun_sets(partido, sets_local, sets_rival)
        if _set_esta_cerrado(p_l, p_r, limit):
            if p_l > p_r:
                sets_local += 1
            else:
                sets_rival += 1
    return sets_local, sets_rival


def detect_set_activo(partido):
    """Primer set sin cerrar; si todos están cerrados, el último con datos."""
    sets_nums = sorted(_rows_by_set(partido).keys())
    if not sets_nums:
        return 1
    sets_local = sets_rival = 0
    for s in sets_nums:
        p_l, p_r = calc_set_score(partido, s)
        limit = limite_puntos_segun_sets(partido, sets_local, sets_rival)
        if not _set_esta_cerrado(p_l, p_r, limit):
            return s
        if p_l > p_r:
            sets_local += 1
        else:
            sets_rival += 1
    return max(sets_nums)


def get_sets_con_datos(partido):
    """Lista ordenada de números de set con al menos un registro."""
    return sorted(_rows_by_set(partido).keys())


def build_partido_snapshot(partido):
    """Marcador y set activo desde BD para pintar la UI sin esperar al fetch."""
    set_activo = detect_set_activo(partido)
    p_local, p_rival = calc_set_score(partido, set_activo)
    sets_local, sets_rival = count_sets_won(partido)
    return {
        'set_activo': set_activo,
        'puntos_local': p_local,
        'puntos_rival': p_rival,
        'sets_local': sets_local,
        'sets_rival': sets_rival,
        'sets_con_datos': get_sets_con_datos(partido),
    }


def marcador_resumen(partido):
    """Sets ganados y parciales para las tarjetas de historial del dashboard.

    Una sola carga de filas por partido (caché de `_get_match_rows`). No inventa
    un 0-0 si no hubo scout: `tiene_scout` queda a False.
    """
    sets_nums = get_sets_con_datos(partido)
    if not sets_nums:
        return {
            'sets_local': 0,
            'sets_rival': 0,
            'parciales': [],
            'tiene_scout': False,
            'victoria': None,
        }

    parciales = []
    for set_n in sets_nums:
        p_local, p_rival = calc_set_score(partido, set_n)
        parciales.append({'set': set_n, 'local': p_local, 'rival': p_rival})

    sets_local, sets_rival = count_sets_won(partido)
    victoria = None
    if sets_local != sets_rival:
        victoria = sets_local > sets_rival

    return {
        'sets_local': sets_local,
        'sets_rival': sets_rival,
        'parciales': parciales,
        'tiene_scout': True,
        'victoria': victoria,
    }


def merito_y_error_rival(partido, set_num):
    """(puntos de mérito propio en saque/ataque/bloqueo, errores forzados al rival)."""
    rows = _rows_for(partido, set_num)
    merito = sum(1 for r in rows if r['accion'] in _ACCIONES_PUNTO_LOCAL and r['calidad'] == '++')
    err_rival = sum(1 for r in rows if r['accion'] == 'ERROR_RIVAL')
    return merito, err_rival


def origen_puntos_totales(partido, set_num=None):
    """Desglose de puntos propios por fundamento + errores forzados (gráfico
    'Origen de los puntos')."""
    rows = _rows_for(partido, set_num)
    return {
        'Ataque': sum(1 for r in rows if r['accion'] == 'ATAQUE' and r['calidad'] == '++'),
        'Saque': sum(1 for r in rows if r['accion'] == 'SAQUE' and r['calidad'] == '++'),
        'Bloqueo': sum(1 for r in rows if r['accion'] == 'BLOQUEO' and r['calidad'] == '++'),
        'Error Rival': sum(1 for r in rows if r['accion'] == 'ERROR_RIVAL'),
    }


def _phase_efficiency(rows, fases, acciones=None):
    fases_set = set(fases)
    phase_rows = [r for r in rows if r['tipo_fase'] in fases_set]
    if acciones:
        acciones_set = set(acciones)
        phase_rows = [r for r in phase_rows if r['accion'] in acciones_set]
    wins = sum(1 for r in phase_rows if _es_punto_local(r))
    losses = sum(1 for r in phase_rows if _es_punto_rival(r))
    total = wins + losses
    if total == 0:
        return None
    return round(wins / total * 100, 1)


def _pct_es(num, den):
    """Porcentaje en castellano: 50 o 58,3. Sin dato si el denominador es 0."""
    if not den:
        return None
    pct = num / den * 100
    rounded = round(pct, 1)
    if abs(rounded - round(rounded)) < 0.05:
        return str(int(round(rounded)))
    return f'{rounded:.1f}'.replace('.', ',')


def _frac_txt(ganados, total):
    if not total:
        return '—'
    return f'{ganados}/{total} · {_pct_es(ganados, total)}%'


def _phase_record(rows, fases):
    """Rallies cerrados en esas fases: ganados, total y el texto con la cuenta."""
    fases_set = set(fases)
    phase_rows = [r for r in rows if r.get('tipo_fase') in fases_set]
    ganados = sum(1 for r in phase_rows if _es_punto_local(r))
    perdidos = sum(1 for r in phase_rows if _es_punto_rival(r))
    total = ganados + perdidos
    return {
        'ganados': ganados,
        'total': total,
        'pct': round(ganados / total * 100, 1) if total else None,
        'txt': _frac_txt(ganados, total) if total else '—',
    }


def registro_k1(partido, set_num):
    """Puntos ganados al recibir (side-out).

    El ataque que cierra ese rally suele quedar anotado en K2, porque la
    recepción ya pasó la fase a transición. Por eso la cuenta incluye K1 y K2.
    """
    return _phase_record(_rows_for(partido, set_num), ['K1', 'K2'])


def registro_k0(partido, set_num):
    """Puntos ganados al sacar (break). Solo la fase K0."""
    return _phase_record(_rows_for(partido, set_num), ['K0'])


def frase_set(set_num, score, k1, k0, merito, err_rival, score_local=None):
    """Una frase que se puede leer en el banquillo, con la cuenta al lado del %."""
    if set_num:
        partes = [f'Set {set_num}, {score}.']
    else:
        partes = [f'Partido {score}.']
    if k1.get('total'):
        partes.append(
            'Puntos ganados en K1 (side-out): '
            f"{k1['ganados']} de {k1['total']} ({_pct_es(k1['ganados'], k1['total'])}%)."
        )
    if k0.get('total'):
        partes.append(
            'Puntos ganados en K0 (break): '
            f"{k0['ganados']} de {k0['total']} ({_pct_es(k0['ganados'], k0['total'])}%)."
        )
    if merito or err_rival:
        if score_local is not None and merito + err_rival == score_local and score_local:
            partes.append(f'De {score_local} puntos, {merito} son mérito y {err_rival} error del rival.')
        else:
            partes.append(f'Mérito {merito}, error del rival {err_rival}.')
    return ' '.join(partes)


def calc_sideout_pct(partido, set_num):
    """% de puntos ganados al recibir (K1 y K2). Sin rallies cerrados, no hay %."""
    return registro_k1(partido, set_num)['pct']


def calc_breakpoint_pct(partido, set_num):
    """% de puntos ganados con nuestro saque (fase K0)."""
    return registro_k0(partido, set_num)['pct']


def calc_rival_sideout_pct(partido, set_num):
    """Aproximación del side-out rival cuando nosotros sacamos (K0)."""
    rows = _rows_for(partido, set_num)
    k0 = [r for r in rows if r['tipo_fase'] == 'K0']
    rival_wins = sum(1 for r in k0 if _es_punto_rival(r))
    our_wins = sum(1 for r in k0 if _es_punto_local(r))
    total = rival_wins + our_wins
    if total == 0:
        return None
    return round(rival_wins / total * 100, 1)


def _fund_counts(rows, accion):
    pp = p = eq = m = mm = 0
    for r in rows:
        if r['accion'] != accion:
            continue
        cal = r['calidad']
        if cal == '++':
            pp += 1
        elif cal == '+':
            p += 1
        elif cal == '=':
            eq += 1
        elif cal == '-':
            m += 1
        elif cal == '--':
            mm += 1
    total = pp + p + eq + m + mm
    return {'pp': pp, 'p': p, 'eq': eq, 'm': m, 'mm': mm, 'total': total}


def player_box_row(jugadora, rows_jugadora):
    """`rows_jugadora`: filas del set ya filtradas a esta jugadora (cualquier
    acción); aquí se restringe a los fundamentos de scouting (más los toques
    de red, que cuentan como error individual aunque no tengan columna propia)."""
    fund_set = set(FUNDAMENTOS_SCOUT)
    j_rows = [r for r in rows_jugadora if r['accion'] in fund_set or r['accion'] == 'RED']
    if not j_rows:
        return None

    saque = _fund_counts(j_rows, 'SAQUE')
    rec = _fund_counts(j_rows, 'RECEPCION')
    col = _fund_counts(j_rows, 'COLOCACION')
    atq = _fund_counts(j_rows, 'ATAQUE')
    blo = _fund_counts(j_rows, 'BLOQUEO')
    defn = _fund_counts(j_rows, 'DEFENSA')

    puntos = sum(1 for r in j_rows if r['calidad'] == '++')
    errores = sum(1 for r in j_rows if r['calidad'] == '--' or r['accion'] == 'RED')
    balance = puntos - errores
    acciones = len(j_rows)

    swings = atq['total']
    kills = atq['pp']
    hit_err = atq['mm']
    hit_pct = round((kills - hit_err) / swings, 3) if swings > 0 else None

    rec_pos = rec['pp'] + rec['p']
    def_pos = defn['pp'] + defn['p']
    rec_pct = round(rec_pos / rec['total'] * 100, 1) if rec['total'] > 0 else None

    return {
        'id': jugadora.id,
        'dorsal': jugadora.dorsal,
        'nombre': jugadora.nombre,
        'acciones': acciones,
        'balance': balance,
        'puntos': puntos,
        'errores': errores,
        'scored_minus_err': balance,
        'ataque_swings': swings,
        'ataque_kills': kills,
        'ataque_err': hit_err,
        'ataque_pct': hit_pct,
        'bloqueo_pts': blo['pp'],
        'bloqueo_toques': blo['p'] + blo['eq'],
        'bloqueo_err': blo['mm'],
        'asistencias': col['pp'] + col['p'] + col['eq'],
        'colocacion_err': col['mm'],
        'defensas': defn['pp'] + defn['p'] + defn['eq'],
        'defensa_err': defn['mm'],
        'recepciones': rec['total'],
        'recepcion_pos': rec_pos,
        'recepcion_err': rec['mm'],
        'recepcion_pct': rec_pct,
        'control_balon_pos': rec_pos + def_pos,
        'control_balon_err': rec['mm'] + defn['mm'],
        'saques': saque['total'],
        'saque_aces': saque['pp'],
        'saque_err': saque['mm'],
        'efi_global': round(max(0, balance / acciones * 100), 1) if acciones else 0,
    }


def _jugadoras_en_set(partido, set_num):
    rows = _rows_for(partido, set_num)
    ids = {r['jugadora_id'] for r in rows if r['jugadora_id'] is not None}
    for rot in _rotaciones_por_set(partido).get(int(set_num), []):
        for field in _ROTACIONES_CAMPOS:
            val = getattr(rot, field)
            if val:
                ids.add(val)
    mapa = _jugadoras_map(partido)
    jugadoras = [mapa[i] for i in ids if i in mapa]
    jugadoras.sort(key=lambda j: (j.dorsal is None, j.dorsal))
    return jugadoras


def _totals_row(players):
    if not players:
        return None
    keys = [
        'acciones', 'balance', 'puntos', 'errores', 'scored_minus_err',
        'ataque_swings', 'ataque_kills', 'ataque_err',
        'bloqueo_pts', 'bloqueo_toques', 'bloqueo_err',
        'asistencias', 'colocacion_err', 'defensas', 'defensa_err',
        'recepciones', 'recepcion_err', 'saques', 'saque_aces', 'saque_err',
    ]
    totals = {k: sum(p.get(k, 0) or 0 for p in players) for k in keys}
    swings = totals['ataque_swings']
    totals['ataque_pct'] = round((totals['ataque_kills'] - totals['ataque_err']) / swings, 3) if swings else None
    rec = totals['recepciones']
    if rec > 0:
        rec_pos = sum(
            (p.get('recepciones', 0) - p.get('recepcion_err', 0))
            for p in players
        )
        totals['recepcion_pct'] = round(rec_pos / rec * 100, 1)
    else:
        totals['recepcion_pct'] = None
    totals['nombre'] = 'TOTAL EQUIPO'
    totals['dorsal'] = ''
    totals['efi_global'] = round(max(0, totals['balance'] / totals['acciones'] * 100), 1) if totals['acciones'] else 0
    return totals


def build_set_report(partido, set_num):
    rows_set = _rows_for(partido, set_num)
    local, rival = calc_set_score(partido, set_num)

    rows_by_jugadora = defaultdict(list)
    for r in rows_set:
        if r['jugadora_id'] is not None:
            rows_by_jugadora[r['jugadora_id']].append(r)

    players = []
    for j in _jugadoras_en_set(partido, set_num):
        row = player_box_row(j, rows_by_jugadora.get(j.id, []))
        if row:
            players.append(row)
    players.sort(key=lambda x: (-x['balance'], -x['puntos']))
    k1 = registro_k1(partido, set_num)
    k0 = registro_k0(partido, set_num)
    merito, err_rival = merito_y_error_rival(partido, set_num)
    score = f'{local}–{rival}'
    return {
        'set_num': set_num,
        'score_local': local,
        'score_rival': rival,
        'score': score,
        'sideout_pct': calc_sideout_pct(partido, set_num),
        'breakpoint_pct': calc_breakpoint_pct(partido, set_num),
        'rival_sideout_pct': calc_rival_sideout_pct(partido, set_num),
        'k1': k1,
        'k0': k0,
        'frase': frase_set(set_num, score, k1, k0, merito, err_rival, local),
        'lectura': lectura_equipo(rows_set),
        'jugadoras': players,
        'totales': _totals_row(players),
    }


def build_quick_set_report(partido, set_num):
    report = build_set_report(partido, set_num)
    # Subconjunto para tabla rápida en banquillo
    report['tabla_rapida'] = [
        {
            'id': p['id'],
            'dorsal': p['dorsal'],
            'nombre': p['nombre'],
            'balance': p['balance'],
            'puntos': p['puntos'],
            'errores': p['errores'],
            'ataque_kills': p['ataque_kills'],
            'ataque_err': p['ataque_err'],
            'ataque_pct': p['ataque_pct'],
            'recepciones': p['recepciones'],
            'recepcion_err': p['recepcion_err'],
            'saque_aces': p['saque_aces'],
            'saque_err': p['saque_err'],
            'bloqueo_pts': p['bloqueo_pts'],
            'asistencias': p['asistencias'],
            'colocacion_err': p['colocacion_err'],
            'defensas': p['defensas'],
            'defensa_err': p['defensa_err'],
            'alerta': _candidata_cambio(p),
        }
        for p in report['jugadoras']
    ]
    return report


def _alto_volumen_buen_ratio(positivos, errores, min_toques=10, min_ratio=0.80):
    """True si hay volumen suficiente y la tasa de acierto supera el umbral."""
    positivos = positivos or 0
    errores = errores or 0
    total = positivos + errores
    if total < min_toques:
        return False
    return positivos / total >= min_ratio


def _candidata_cambio(p):
    """Fila roja en banquillo: sustitución sugerida, sin castigar roles defensivos eficaces."""
    if p.get('asistencias', 0) >= 5 and p.get('colocacion_err', 0) == 0:
        return p['balance'] < -3

    if _alto_volumen_buen_ratio(p.get('defensas'), p.get('defensa_err')):
        return p['balance'] <= -3
    if _alto_volumen_buen_ratio(p.get('recepcion_pos'), p.get('recepcion_err')):
        return p['balance'] <= -3

    if p['puntos'] == 0 and p['errores'] >= 2:
        return True
    return p['balance'] <= -3


def _player_destacado(p, detalle):
    return {
        'id': p['id'],
        'dorsal': p['dorsal'],
        'nombre': p['nombre'],
        'detalle': detalle,
    }


def _eficacia_recepcion(p):
    total = p.get('recepciones') or 0
    if total == 0:
        return None
    err = p.get('recepcion_err') or 0
    return (total - err) / total


def _eficacia_defensa(p):
    buenas = p.get('defensas') or 0
    err = p.get('defensa_err') or 0
    total = buenas + err
    if total == 0:
        return None
    return buenas / total


def _mejor_fundamento_volumen_min_eficacia(
    players, volumen_fn, eficacia_fn, detalle_fn, min_eficacia=0.80,
):
    """Entre jugadoras con eficacia >= umbral, gana la de mayor volumen."""
    candidatas = []
    for p in players:
        vol = volumen_fn(p)
        efic = eficacia_fn(p)
        if vol < 1 or efic is None or efic < min_eficacia:
            continue
        candidatas.append((vol, efic, p))
    if not candidatas:
        return None
    top = max(candidatas, key=lambda x: (x[0], x[1]))[2]
    return _player_destacado(top, detalle_fn(top))


def calc_k1_complex_pct(partido, set_num):
    """Calidad del complejo recepción+ataque: (++ − −−) / total acciones."""
    rows = _rows_for(partido, set_num)
    acciones = {'RECEPCION', 'ATAQUE'}
    pp = mm = total = 0
    for r in rows:
        if r['accion'] in acciones:
            total += 1
            if r['calidad'] == '++':
                pp += 1
            elif r['calidad'] == '--':
                mm += 1
    if total == 0:
        return 0
    return round(max(0, ((pp - mm) / total) * 100))


def calc_k2_complex_pct(partido, set_num):
    """Calidad del complejo saque+bloqueo+defensa: (++ − −−) / total acciones."""
    rows = _rows_for(partido, set_num)
    acciones = {'SAQUE', 'BLOQUEO', 'DEFENSA'}
    pp = mm = total = 0
    for r in rows:
        if r['accion'] in acciones:
            total += 1
            if r['calidad'] == '++':
                pp += 1
            elif r['calidad'] == '--':
                mm += 1
    if total == 0:
        return 0
    return round(max(0, ((pp - mm) / total) * 100))


def _leaders_from_players(players):
    """Tres líderes independientes a partir de filas de jugadora."""
    if not players:
        return {'estrella': None, 'maxima_anotadora': None, 'mejor_saque': None}

    estrella = max(players, key=lambda p: (p['balance'], p['puntos']))
    estrella_out = None
    if estrella.get('acciones', 1) > 0:
        sign = '+' if estrella['balance'] > 0 else ''
        estrella_out = _player_destacado(estrella, f"{sign}{estrella['balance']} saldo")

    max_anot = max(players, key=lambda p: (p['ataque_kills'], p.get('ataque_pct') or -1))
    max_anot_out = None
    if max_anot['ataque_kills'] > 0:
        max_anot_out = _player_destacado(max_anot, f"{max_anot['ataque_kills']} pts")

    mejor_srv_out, _ = _extremos_muestra(
        players,
        lambda p: p.get('saques') or 0,
        lambda p: (p.get('saques') or 0) - (p.get('saque_err') or 0),
        lambda p: (
            f"{(p.get('saques') or 0) - (p.get('saque_err') or 0)}/{p.get('saques') or 0}"
            f" · {p.get('saque_aces', 0)} aces, {p.get('saque_err', 0)} err"
        ),
    )

    return {
        'estrella': estrella_out,
        'maxima_anotadora': max_anot_out,
        'mejor_saque': mejor_srv_out,
    }


def _peor_errores(players, key_err, min_err=1):
    candidatas = [p for p in players if (p.get(key_err) or 0) >= min_err]
    if not candidatas:
        return None
    worst = max(candidatas, key=lambda p: p.get(key_err) or 0)
    err = worst[key_err]
    label = f"{err} err" if err == 1 else f"{err} errores"
    return _player_destacado(worst, label)


# Por debajo de esto un % no nombra a nadie: 1 de 1 no es una lectura.
MIN_INTENTOS_NOMBRE = 5
# "A mejorar" solo si queda claramente por debajo del equipo, no por ser la segunda.
MARGEN_PEOR = 0.15


def _wilson_lower(ok, n, z=1.96):
    """Límite inferior del porcentaje. 12/13 queda por encima de 1/1 y de 5/5.

    Un 100% con un solo intento casi no dice nada; el mismo acierto repetido
    doce veces sí. Por eso no se ordena por el porcentaje pelado.
    """
    if not n or ok is None:
        return None
    phat = max(0.0, min(1.0, ok / n))
    z2 = z * z
    denom = 1 + z2 / n
    center = (phat + z2 / (2 * n)) / denom
    margin = (z / denom) * (phat * (1 - phat) / n + z2 / (4 * n * n)) ** 0.5
    return center - margin


def _extremos_muestra(players, n_fn, ok_fn, detalle_fn):
    """Mejor = quien lo ha hecho bien y muchas veces. A mejorar = quien, con
    muestra, está claramente por debajo del equipo. Nunca es la misma."""
    equipo_ok = sum(ok_fn(p) or 0 for p in players)
    equipo_n = sum(n_fn(p) or 0 for p in players)
    equipo_rate = equipo_ok / equipo_n if equipo_n else None
    ranked = []
    for p in players:
        n = n_fn(p) or 0
        if n < MIN_INTENTOS_NOMBRE:
            continue
        ok = ok_fn(p) or 0
        cota = _wilson_lower(ok, n)
        if cota is None:
            continue
        ranked.append((cota, ok / n, p))
    if not ranked:
        return None, None
    ranked.sort(key=lambda item: item[0], reverse=True)
    mejor_p = ranked[0][2]
    mejor = _player_destacado(mejor_p, detalle_fn(mejor_p))
    peor = None
    if len(ranked) > 1 and equipo_rate is not None:
        peor_rate, _, peor_p = min(ranked, key=lambda item: item[1])
        if peor_p.get('id') != mejor_p.get('id') and peor_rate <= equipo_rate - MARGEN_PEOR:
            peor = _player_destacado(peor_p, detalle_fn(peor_p))
    return mejor, peor


def _destacados_from_players(players, min_ataques=3):
    """Cara y cruz por fundamento.

    min_ataques se conserva por compatibilidad de la firma; el mínimo real
    para nombrar a alguien es MIN_INTENTOS_NOMBRE.
    """
    del min_ataques

    def _ataque_detalle(p):
        return f"{p['ataque_kills']}/{p['ataque_swings']} puntos · {p['ataque_err']} err"

    mejor_ataque, peor_ataque = _extremos_muestra(
        players,
        lambda p: p.get('ataque_swings') or 0,
        lambda p: p.get('ataque_kills') or 0,
        _ataque_detalle,
    )

    mejor_recepcion, peor_recepcion = _extremos_muestra(
        players,
        lambda p: p.get('recepciones') or 0,
        lambda p: p.get('recepcion_pos') or 0,
        lambda p: f"{p.get('recepcion_pos', 0)}/{p.get('recepciones', 0)} positivas · {p.get('recepcion_err', 0)} err",
    )

    def _saque_dentro(p):
        return (p.get('saques') or 0) - (p.get('saque_err') or 0)

    mejor_saque, peor_saque = _extremos_muestra(
        players,
        lambda p: p.get('saques') or 0,
        _saque_dentro,
        lambda p: f"{_saque_dentro(p)}/{p.get('saques') or 0} · {p.get('saque_aces', 0)} aces, {p.get('saque_err', 0)} err",
    )

    def _blo_total(p):
        return (p.get('bloqueo_pts') or 0) + (p.get('bloqueo_toques') or 0) + (p.get('bloqueo_err') or 0)

    mejor_bloqueo, peor_bloqueo = _extremos_muestra(
        players,
        _blo_total,
        lambda p: p.get('bloqueo_pts') or 0,
        lambda p: f"{p.get('bloqueo_pts', 0)}/{_blo_total(p)} puntos · {p.get('bloqueo_err', 0)} err",
    )

    def _def_total(p):
        return (p.get('defensas') or 0) + (p.get('defensa_err') or 0)

    mejor_defensa, peor_defensa = _extremos_muestra(
        players,
        _def_total,
        lambda p: p.get('defensas') or 0,
        lambda p: f"{p.get('defensas', 0)}/{_def_total(p)} · {p.get('defensa_err', 0)} err",
    )

    return {
        'ataque': {'mejor': mejor_ataque, 'a_mejorar': peor_ataque},
        'recepcion': {'mejor': mejor_recepcion, 'a_mejorar': peor_recepcion},
        'saque': {'mejor': mejor_saque, 'a_mejorar': peor_saque},
        'bloqueo': {'mejor': mejor_bloqueo, 'a_mejorar': peor_bloqueo},
        'defensa': {'mejor': mejor_defensa, 'a_mejorar': peor_defensa},
    }


def _aggregate_players_stats(detalle_sets):
    """Suma estadísticas de jugadoras a través de varios sets."""
    agg = {}
    sum_keys = [
        'balance', 'puntos', 'errores', 'ataque_kills', 'ataque_err', 'ataque_swings',
        'saque_aces', 'saque_err', 'saques', 'recepcion_pos', 'recepcion_err', 'recepciones',
        'bloqueo_pts', 'bloqueo_toques', 'bloqueo_err',
        'defensas', 'defensa_err', 'asistencias', 'colocacion_err',
    ]
    for sd in detalle_sets:
        for j in sd['jugadoras']:
            jid = j['id']
            if jid not in agg:
                agg[jid] = {
                    'id': jid,
                    'dorsal': j['dorsal'],
                    'nombre': j['nombre'],
                    'acciones': 0,
                    **{k: 0 for k in sum_keys},
                }
            row = agg[jid]
            row['acciones'] += j.get('acciones', 0) or 0
            for k in sum_keys:
                row[k] += j.get(k, 0) or 0
    players = list(agg.values())
    for p in players:
        swings = p['ataque_swings']
        p['ataque_pct'] = round((p['ataque_kills'] - p['ataque_err']) / swings, 3) if swings else None
    return players


def build_match_totals(partido, detalle_sets):
    """Box score agregado de todo el partido (solo si hay más de un set)."""
    if len(detalle_sets) <= 1:
        return None
    players = _aggregate_players_stats(detalle_sets)
    players.sort(key=lambda x: (-x['balance'], -x['puntos']))
    sets_local, sets_rival = count_sets_won(partido)
    return {
        'label': 'TOTAL PARTIDO',
        'score': f'{sets_local}–{sets_rival}',
        'score_local': sets_local,
        'score_rival': sets_rival,
        'jugadoras': players,
        'totales': _totals_row(players),
        'sideout_pct': calc_sideout_pct(partido, None),
        'k1': registro_k1(partido, None),
        'k0': registro_k0(partido, None),
    }


def build_set_leaders(partido, set_num):
    """Tres líderes independientes del set para el panel en banquillo."""
    report = build_set_report(partido, set_num)
    return _leaders_from_players(report['jugadoras'])


def build_destacados_por_accion(partido, set_num, min_ataques=3):
    """Cara y cruz por fundamento para el panel lateral en vivo."""
    report = build_set_report(partido, set_num)
    return _destacados_from_players(report['jugadoras'], min_ataques)


def build_match_summary(partido):
    resumen = []
    for s in sorted(_rows_by_set(partido).keys()):
        local, rival = calc_set_score(partido, s)
        merito, err_rival = merito_y_error_rival(partido, s)
        k1 = registro_k1(partido, s)
        k0 = registro_k0(partido, s)
        score = f'{local}–{rival}'
        resumen.append({
            'set_num': s,
            'score_local': local,
            'score_rival': rival,
            'score': score,
            'sideout_pct': calc_sideout_pct(partido, s),
            'rival_sideout_pct': calc_rival_sideout_pct(partido, s),
            'breakpoint_pct': calc_breakpoint_pct(partido, s),
            'k1': k1,
            'k0': k0,
            'k1_txt': k1['txt'],
            'k0_txt': k0['txt'],
            'frase': frase_set(s, score, k1, k0, merito, err_rival, local),
            'puntos_merito': merito,
            'puntos_err_rival': err_rival,
        })
    return resumen


def build_full_report(partido, set_filter='global'):
    summary = build_match_summary(partido)
    if set_filter == 'global':
        sets_nums = [r['set_num'] for r in summary]
    else:
        try:
            sets_nums = [int(set_filter)]
        except (TypeError, ValueError):
            sets_nums = [r['set_num'] for r in summary]

    detalle_sets = []
    for s in sets_nums:
        sd = build_set_report(partido, s)
        sd['zonas'] = zone_performance(partido, s)
        sd['zonas_tienen_datos'] = zonas_tienen_datos(sd['zonas'])
        sd['zonas_pista'] = zonas_en_orden_pista(
            sd['zonas'], minivoley=partido.modalidad == 'MINIVOLEY',
        )
        sd['trazo'] = trazo_analysis(partido, s)
        sd['rotacion'] = rotation_matrix(partido, s)
        sd['racha_maxima'] = calc_racha_maxima(partido, s)
        sd['run_chart'] = build_run_chart(partido, s)
        sd['k1_efi'] = calc_k1_complex_pct(partido, s)
        sd['k2_efi'] = calc_k2_complex_pct(partido, s)
        sd['lideres'] = _leaders_from_players(sd['jugadoras'])
        sd['destacados_por_accion'] = _destacados_from_players(sd['jugadoras'])
        detalle_sets.append(sd)

    detalle_total = build_match_totals(partido, detalle_sets) if set_filter == 'global' else None

    resumen_relevante = summary if set_filter == 'global' else [
        r for r in summary if r['set_num'] in sets_nums
    ]
    puntos_merito_total = sum(r['puntos_merito'] for r in resumen_relevante)
    puntos_err_rival_total = sum(r['puntos_err_rival'] for r in resumen_relevante)
    puntos_rival_total = sum(r['score_rival'] for r in resumen_relevante)

    return {
        'resumen_sets': summary,
        'detalle_sets': detalle_sets,
        'detalle_total': detalle_total,
        'set_filter': set_filter,
        'destacadas': build_destacadas(detalle_sets),
        'resumen_totales': {
            'puntos_merito': puntos_merito_total,
            'puntos_err_rival': puntos_err_rival_total,
            'puntos_rival': puntos_rival_total,
        },
    }


def build_destacadas(detalle_sets, min_ataques=3):
    """Líderes y destacados del set o partido para informes."""
    titulo = 'DESTACADAS DEL PARTIDO' if len(detalle_sets) > 1 else 'DESTACADAS DEL SET'
    players = _aggregate_players_stats(detalle_sets)
    lideres = _leaders_from_players(players)
    destacados = _destacados_from_players(players, min_ataques)
    return {
        'titulo': titulo,
        'lideres': lideres,
        'destacados_por_accion': destacados,
        # Alias planos para plantillas que usan claves antiguas
        'estrella': lideres['estrella'],
        'max_anotadora': lideres['maxima_anotadora'],
        'lider_saque': lideres['mejor_saque'],
    }


def zona_heatmap_class(ataque_pct, ataque_total):
    """Clases Tailwind del mapa de zonas según eficacia de ataque."""
    if not ataque_total or ataque_pct is None:
        return 'bg-elevated/40 text-slate-500 border-slate-800'
    if ataque_pct >= 20:
        return 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40'
    if ataque_pct >= 0:
        return 'bg-emerald-900/20 text-emerald-400 border-emerald-900/40'
    return 'bg-rose-500/20 text-rose-300 border-rose-500/40'


def zone_performance(partido, set_num):
    """Rendimiento de Ataque y Bloqueo por zona de pista (1-6), a partir del
    campo `zona` que el Modo Rápido guarda en cada acción. Solo cuenta
    acciones con zona conocida (colocación, líbero y Modo Avanzado no la
    llevan, y quedan fuera de este desglose).

    Devuelve una lista de dicts por zona con puntos/errores/% de acierto de
    Ataque, y lo mismo de Bloqueo cuando la zona es de red (2, 3, 4).
    """
    rows = [r for r in _rows_for(partido, set_num) if r['zona'] is not None]
    rows_by_zone = defaultdict(list)
    for r in rows:
        rows_by_zone[r['zona']].append(r)

    max_z = _max_zona_partido(partido)
    zonas = []
    for z in range(1, max_z + 1):
        z_rows = rows_by_zone.get(z, [])
        atq = _fund_counts(z_rows, 'ATAQUE')
        blo = _fund_counts(z_rows, 'BLOQUEO')
        atq_pct = round((atq['pp'] - atq['mm']) / atq['total'] * 100, 1) if atq['total'] else None
        blo_pct = round((blo['pp'] - blo['mm']) / blo['total'] * 100, 1) if blo['total'] else None
        zonas.append({
            'zona': z,
            'es_red': z in (2, 3, 4),
            'ataque_total': atq['total'],
            'ataque_pts': atq['pp'],
            'ataque_err': atq['mm'],
            'ataque_pct': atq_pct,
            'bloqueo_total': blo['total'],
            'bloqueo_pts': blo['pp'],
            'bloqueo_err': blo['mm'],
            'bloqueo_pct': blo_pct,
            'heatmap_class': zona_heatmap_class(atq_pct, atq['total']),
        })
    return zonas


def zonas_tienen_datos(zonas):
    return any((z.get('ataque_total') or 0) > 0 or (z.get('bloqueo_total') or 0) > 0 for z in zonas)


def zonas_en_orden_pista(zonas, minivoley=False):
    """Zonas en el orden visual de la pista (red arriba)."""
    orden = (3, 2, 4, 1) if minivoley else (4, 3, 2, 5, 6, 1)
    por_zona = {z['zona']: z for z in zonas}
    return [por_zona[z] for z in orden if z in por_zona]


def _max_zona_partido(partido):
    return 4 if getattr(partido, 'modalidad', None) == 'MINIVOLEY' else 6


def _celdas_por_zona(rows, zona_key, max_z):
    """Cuenta filas por valor de zona_key (1..max_z). Devuelve (celdas, n_total)."""
    counts = {z: 0 for z in range(1, max_z + 1)}
    for r in rows:
        z = r.get(zona_key)
        if z is None:
            continue
        try:
            z = int(z)
        except (TypeError, ValueError):
            continue
        if 1 <= z <= max_z:
            counts[z] += 1
    total = sum(counts.values())
    celdas = []
    for z in range(1, max_z + 1):
        n = counts[z]
        celdas.append({
            'zona': z,
            'n': n,
            'pct': round(n / total * 100, 1) if total else 0.0,
        })
    return celdas, total


def _top_zona(celdas):
    if not celdas:
        return None
    best = max(celdas, key=lambda c: c['n'])
    return best if best['n'] > 0 else None


def _bloque_distribucion(celdas, n, total_universo=None):
    """Bloque listo para plantilla: celdas + cobertura si hay universo (p.ej. todos los aces)."""
    top = _top_zona(celdas)
    out = {
        'celdas': celdas,
        'n': n,
        'top_zona': top,
        'top_label': f"Z{top['zona']} ({top['pct']}%)" if top else None,
    }
    if total_universo is not None:
        con = n
        sin = max(0, total_universo - con)
        out['total'] = total_universo
        out['con_destino'] = con
        out['sin_destino'] = sin
        out['cobertura_pct'] = round(con / total_universo * 100, 1) if total_universo else None
    return out


def trazo_analysis(partido, set_num):
    """Análisis estadístico del Trazo y recepción por zona.

    Fiabilidad:
    - Destinos de saque/ataque: solo calidad ``++`` con ``zona_destino``
      (los errores no piden destino en la app).
    - Recepción: ``zona`` de RECEPCION = dónde nos llega el saque rival.
    - Flujos ataque: solo puntos con ``zona`` (origen) y ``zona_destino``.

    Perspectiva cancha rival (6×6): fila lejos 1-6-5, cerca 2-3-4
    (como el sheet de captura). Minivoley: 2×2 → 1-2 / 4-3.
    """
    rows = _rows_for(partido, set_num)
    max_z = _max_zona_partido(partido)
    # Destino Trazo = campo RIVAL (como el sheet de captura).
    court_rival = [[1, 2], [4, 3]] if max_z == 4 else [[1, 6, 5], [2, 3, 4]]
    # Recepción = nuestro campo (misma ordenación que el grid de juego).
    court_propio = [[3, 2], [4, 1]] if max_z == 4 else [[4, 3, 2], [5, 6, 1]]

    def court_from(celdas, court_rows):
        lookup = {c['zona']: c for c in celdas}
        return [
            [lookup.get(z, {'zona': z, 'n': 0, 'pct': 0.0}) for z in row]
            for row in court_rows
        ]

    aces = [r for r in rows if r['accion'] == 'SAQUE' and r['calidad'] == '++']
    aces_dest = [r for r in aces if r.get('zona_destino')]
    saque_celdas, saque_n = _celdas_por_zona(aces_dest, 'zona_destino', max_z)
    saque = _bloque_distribucion(saque_celdas, saque_n, total_universo=len(aces))
    saque['court'] = court_from(saque_celdas, court_rival)

    kills = [r for r in rows if r['accion'] == 'ATAQUE' and r['calidad'] == '++']
    kills_dest = [r for r in kills if r.get('zona_destino')]
    atq_celdas, atq_n = _celdas_por_zona(kills_dest, 'zona_destino', max_z)
    ataque = _bloque_distribucion(atq_celdas, atq_n, total_universo=len(kills))
    ataque['court'] = court_from(atq_celdas, court_rival)

    recepciones = [r for r in rows if r['accion'] == 'RECEPCION' and r.get('zona')]
    rec_celdas, rec_n = _celdas_por_zona(recepciones, 'zona', max_z)
    recepcion = _bloque_distribucion(rec_celdas, rec_n)
    recepcion['court'] = court_from(rec_celdas, court_propio)
    todas_rec = [r for r in rows if r['accion'] == 'RECEPCION']
    recepcion['total'] = len(todas_rec)
    recepcion['con_zona'] = rec_n
    recepcion['sin_zona'] = max(0, len(todas_rec) - rec_n)
    recepcion['cobertura_pct'] = (
        round(rec_n / len(todas_rec) * 100, 1) if todas_rec else None
    )

    flows = defaultdict(int)
    for r in kills_dest:
        o, d = r.get('zona'), r.get('zona_destino')
        if o is None or d is None:
            continue
        try:
            o, d = int(o), int(d)
        except (TypeError, ValueError):
            continue
        if 1 <= o <= max_z and 1 <= d <= max_z:
            flows[(o, d)] += 1
    flujos_n = sum(flows.values())
    flujos = [
        {
            'origen': o,
            'destino': d,
            'n': n,
            'pct': round(n / flujos_n * 100, 1) if flujos_n else 0.0,
            'label': f'Z{o} → Z{d}',
        }
        for (o, d), n in sorted(flows.items(), key=lambda x: (-x[1], x[0][0], x[0][1]))
    ]

    # Matriz completa origen (filas) × destino rival (columnas), solo puntos ++
    # con ambas zonas. Celdas vacías = 0 (útil para ver huecos tácticos).
    zonas_ord = list(range(1, max_z + 1))
    matriz_filas = []
    for o in zonas_ord:
        celdas = []
        row_n = 0
        for d in zonas_ord:
            n = flows.get((o, d), 0)
            row_n += n
            celdas.append({
                'destino': d,
                'n': n,
                'pct': round(n / flujos_n * 100, 1) if flujos_n and n else 0.0,
            })
        matriz_filas.append({'origen': o, 'celdas': celdas, 'total': row_n})
    matriz_ataque = {
        'destinos': zonas_ord,
        'filas': matriz_filas,
        'n': flujos_n,
        'tiene_datos': flujos_n > 0,
    }

    tiene_trazo = saque_n > 0 or atq_n > 0
    tiene_recepcion = rec_n > 0
    tiene_datos = tiene_trazo or tiene_recepcion

    aces_sin = max(0, len(aces) - saque_n)
    kills_sin = max(0, len(kills) - atq_n)
    rec_sin = recepcion.get('sin_zona') or 0

    mensaje_vacio = None
    if not tiene_datos:
        partes = []
        if aces_sin or kills_sin:
            partes.append(
                f'Hay {aces_sin} ace(s) y {kills_sin} punto(s) de ataque sin destino '
                '(Trazo OFF o «Sin destino»). Actívalo en Ajustes y anota destino en Ace / Punto.'
            )
        if rec_sin:
            partes.append(
                f'{rec_sin} recepción(es) sin zona (modo rápido con zona o recepción en cancha).'
            )
        if not partes:
            if not aces and not kills and not todas_rec:
                partes.append('Sin aces, puntos de ataque ni recepciones en este set.')
            else:
                partes.append(
                    'Sin destinos de Trazo ni recepciones con zona en este set.'
                )
        mensaje_vacio = ' '.join(partes)

    aviso_cobertura = None
    if tiene_trazo and (
        (saque.get('sin_destino') or 0) > 0 or (ataque.get('sin_destino') or 0) > 0
    ):
        aviso_cobertura = (
            f'Cobertura incompleta: {saque.get("sin_destino") or 0} ace(s) y '
            f'{ataque.get("sin_destino") or 0} punto(s) de ataque sin destino.'
        )

    return {
        'max_zona': max_z,
        'es_minivoley': max_z == 4,
        'court_rival': court_rival,
        'court_propio': court_propio,
        'saque': saque,
        'ataque': ataque,
        'recepcion': recepcion,
        'flujos_ataque': flujos[:10],
        'flujos_ataque_n': flujos_n,
        'matriz_ataque': matriz_ataque,
        'tiene_trazo': tiene_trazo,
        'tiene_recepcion': tiene_recepcion,
        'tiene_datos': tiene_datos,
        'mensaje_vacio': mensaje_vacio,
        'aviso_cobertura': aviso_cobertura,
        'aces_sin_destino': aces_sin,
        'ataques_sin_destino': kills_sin,
    }


def _lado_del_punto_row(r):
    """Determina qué lado se anotó el punto representado por esta fila, o
    `None` si es una acción intermedia sin desenlace de punto (p.ej. una
    recepción o colocación en juego, calidad '=').

    Mismo criterio que `calc_set_score`: cualquier '++' en Saque/Ataque/
    Bloqueo o un Error del Rival es punto propio; un Punto del Rival o
    cualquier '--' (error directo, sea cual sea la acción) es punto rival.
    """
    if _es_punto_local(r):
        return 'nosotros'
    if _es_punto_rival(r):
        return 'rival'
    return None


def calc_racha(partido, set_num):
    """Racha de puntos consecutivos en curso (momentum) dentro del set.

    Recorre los registros del set en orden cronológico inverso y cuenta
    cuántos puntos seguidos del mismo lado se han anotado justo antes del
    estado actual del marcador (las acciones sin desenlace de punto se
    ignoran).
    """
    rows = _rows_for(partido, set_num)
    racha = 0
    lado = None
    for r in reversed(rows):
        lado_actual = _lado_del_punto_row(r)
        if lado_actual is None:
            continue
        if lado is None:
            lado = lado_actual
            racha = 1
        elif lado_actual == lado:
            racha += 1
        else:
            break
    if racha < 2:
        return {'lado': None, 'racha': 0}
    return {'lado': lado, 'racha': racha}


def calc_racha_maxima(partido, set_num):
    """Racha más larga de puntos consecutivos del mismo lado en todo el set
    (a diferencia de `calc_racha`, que solo mira el momento actual). Útil
    para el informe post-partido: "mayor racha: 5 puntos seguidos".
    """
    rows = _rows_for(partido, set_num)
    lado_actual = None
    racha_actual = 0
    mejor_lado = None
    mejor_racha = 0
    for r in rows:
        lado = _lado_del_punto_row(r)
        if lado is None:
            continue
        if lado == lado_actual:
            racha_actual += 1
        else:
            lado_actual = lado
            racha_actual = 1
        if racha_actual > mejor_racha:
            mejor_racha = racha_actual
            mejor_lado = lado_actual
    if mejor_racha < 2:
        return {'lado': None, 'racha': 0}
    return {'lado': mejor_lado, 'racha': mejor_racha}


def build_run_chart(partido, set_num):
    """Evolución del marcador punto a punto dentro del set: diferencia de
    puntos (nosotros − rival) acumulada tras cada punto disputado, en orden
    cronológico. Sirve para dibujar un "run chart" que visualiza rachas y
    momentos clave de un vistazo.
    """
    rows = _rows_for(partido, set_num)
    diffs = []
    score_local = score_rival = 0
    for r in rows:
        lado = _lado_del_punto_row(r)
        if lado is None:
            continue
        if lado == 'nosotros':
            score_local += 1
        else:
            score_rival += 1
        diffs.append(score_local - score_rival)
    return diffs


def rotation_matrix(partido, set_num):
    rows = _rows_for(partido, set_num)
    rows_by_rotacion = defaultdict(list)
    for r in rows:
        rows_by_rotacion[r['rotacion_num']].append(r)

    matrix = []
    for r_num in range(1, 7):
        r_rows = rows_by_rotacion.get(r_num, [])
        k1 = _phase_efficiency(r_rows, ['K1', 'K2'], ['RECEPCION', 'ATAQUE', 'COLOCACION'])
        k2 = _phase_efficiency(r_rows, ['K0'], ['SAQUE', 'BLOQUEO', 'DEFENSA'])
        matrix.append({
            'rotacion': r_num,
            'k1': k1 if k1 is not None else 0,
            'k2': k2 if k2 is not None else 0,
            'acciones': len(r_rows),
        })
    return matrix


# ── Informe avanzado (scouting técnico con escala completa ++/+ /=/ -/--) ──

FUNDAMENTO_LABELS = {
    'SAQUE': 'Saque',
    'RECEPCION': 'Recepción',
    'COLOCACION': 'Colocación',
    'ATAQUE': 'Ataque',
    'BLOQUEO': 'Bloqueo',
    'DEFENSA': 'Defensa',
}

CALIDAD_LABELS = {
    '++': 'Excelente',
    '+': 'Bueno',
    '=': 'En juego',
    '-': 'Mejorable',
    '--': 'Error',
}

_CALIDAD_PESO = {'++': 2, '+': 1, '=': 0, '-': -1, '--': -2}


def _advanced_fundamento_from_counts(c):
    """Métricas técnicas a partir de recuentos pp/p/eq/m/mm."""
    total = c.get('total', 0)
    if total == 0:
        return None
    pp, p, eq, m, mm = c['pp'], c['p'], c['eq'], c['m'], c['mm']
    peso = pp * 2 + p * 1 + eq * 0 + m * (-1) + mm * (-2)
    max_peso = total * 2
    return {
        'pp': pp, 'p': p, 'eq': eq, 'm': m, 'mm': mm, 'total': total,
        'positivos': pp + p,
        'neutros': eq,
        'negativos': m + mm,
        'saldo_binario': pp - mm,
        'saldo_ponderado': peso,
        'eficacia_binaria': round((pp - mm) / total * 100, 1),
        'eficacia_ponderada': round(peso / max_peso * 100, 1) if max_peso else None,
    }


def _advanced_fundamento_stats(rows, accion):
    c = _fund_counts(rows, accion)
    if c['total'] == 0:
        return None
    block = _advanced_fundamento_from_counts(c)
    block['accion'] = accion
    block['label'] = FUNDAMENTO_LABELS[accion]
    return block


def advanced_player_row(jugadora, rows_jugadora):
    """Fila de jugadora con desglose completo por fundamento y calidad."""
    fund_rows = [r for r in rows_jugadora if r['accion'] in FUNDAMENTOS_SCOUT]
    red = sum(1 for r in rows_jugadora if r['accion'] == 'RED')
    if not fund_rows and red == 0:
        return None

    fundamentos = {}
    for accion in FUNDAMENTOS_SCOUT:
        block = _advanced_fundamento_stats(fund_rows, accion)
        if block:
            fundamentos[accion] = block

    tot = {'pp': 0, 'p': 0, 'eq': 0, 'm': 0, 'mm': 0, 'total': 0}
    for block in fundamentos.values():
        for k in tot:
            tot[k] += block[k]
    totales_calidad = _advanced_fundamento_from_counts(tot) if tot['total'] else None

    puntos = tot['pp']
    errores = tot['mm'] + red
    saldo_pond = (totales_calidad['saldo_ponderado'] if totales_calidad else 0) - red * 2

    fundamentos_cols = [
        fundamentos.get(accion) or {
            'accion': accion, 'label': FUNDAMENTO_LABELS[accion],
            'pp': 0, 'p': 0, 'eq': 0, 'm': 0, 'mm': 0, 'total': 0, 'vacio': True,
        }
        for accion in FUNDAMENTOS_SCOUT
    ]

    return {
        'id': jugadora.id,
        'dorsal': jugadora.dorsal,
        'nombre': jugadora.nombre,
        'red': red,
        'fundamentos': fundamentos,
        'fundamentos_cols': fundamentos_cols,
        'totales_calidad': totales_calidad,
        'acciones': tot['total'] + red,
        'puntos': puntos,
        'errores': errores,
        'saldo_binario': puntos - errores,
        'saldo_ponderado': saldo_pond,
        'efi_ponderada': totales_calidad['eficacia_ponderada'] if totales_calidad else None,
        'efi_binaria': totales_calidad['eficacia_binaria'] if totales_calidad else None,
        **_banquillo_celdas(fundamentos),
    }


def _advanced_team_fundamentos(rows_set):
    return [
        block for accion in FUNDAMENTOS_SCOUT
        if (block := _advanced_fundamento_stats(rows_set, accion))
    ]


def _advanced_complex_from_rows(rows, acciones, label):
    filtered = [r for r in rows if r['accion'] in acciones]
    combined = {'pp': 0, 'p': 0, 'eq': 0, 'm': 0, 'mm': 0, 'total': 0}
    for r in filtered:
        cal = r['calidad']
        if cal == '++':
            combined['pp'] += 1
        elif cal == '+':
            combined['p'] += 1
        elif cal == '=':
            combined['eq'] += 1
        elif cal == '-':
            combined['m'] += 1
        elif cal == '--':
            combined['mm'] += 1
        combined['total'] += 1
    por_fundamento = [
        block for a in acciones
        if (block := _advanced_fundamento_stats(filtered, a))
    ]
    totals = _advanced_fundamento_from_counts(combined) if combined['total'] else None
    return {
        'label': label,
        'acciones': acciones,
        'totales': totals,
        'por_fundamento': por_fundamento,
    }


def _advanced_totals_row(players):
    if not players:
        return None
    agg_funds = {a: {'pp': 0, 'p': 0, 'eq': 0, 'm': 0, 'mm': 0, 'total': 0} for a in FUNDAMENTOS_SCOUT}
    red = sum(p.get('red', 0) for p in players)
    for p in players:
        for accion, block in p['fundamentos'].items():
            for k in agg_funds[accion]:
                agg_funds[accion][k] += block[k]

    fundamentos = {}
    for accion in FUNDAMENTOS_SCOUT:
        c = agg_funds[accion]
        if c['total'] > 0:
            block = _advanced_fundamento_from_counts(c)
            block['accion'] = accion
            block['label'] = FUNDAMENTO_LABELS[accion]
            fundamentos[accion] = block

    tot = {'pp': 0, 'p': 0, 'eq': 0, 'm': 0, 'mm': 0, 'total': 0}
    for block in fundamentos.values():
        for k in tot:
            tot[k] += block[k]
    totales_calidad = _advanced_fundamento_from_counts(tot) if tot['total'] else None

    fundamentos_cols = [
        fundamentos.get(accion) or {
            'accion': accion, 'label': FUNDAMENTO_LABELS[accion],
            'pp': 0, 'p': 0, 'eq': 0, 'm': 0, 'mm': 0, 'total': 0, 'vacio': True,
        }
        for accion in FUNDAMENTOS_SCOUT
    ]

    return {
        'nombre': 'TOTAL EQUIPO',
        'dorsal': '',
        'red': red,
        'fundamentos': fundamentos,
        'fundamentos_cols': fundamentos_cols,
        'totales_calidad': totales_calidad,
        'acciones': tot['total'] + red,
        'puntos': tot['pp'],
        'errores': tot['mm'] + red,
        'saldo_binario': tot['pp'] - tot['mm'] - red,
        'saldo_ponderado': (totales_calidad['saldo_ponderado'] if totales_calidad else 0) - red * 2,
        'efi_ponderada': totales_calidad['eficacia_ponderada'] if totales_calidad else None,
        'efi_binaria': totales_calidad['eficacia_binaria'] if totales_calidad else None,
        **_banquillo_celdas(fundamentos),
    }


def _aggregate_advanced_players(detalle_sets):
    agg = {}
    for sd in detalle_sets:
        for j in sd['jugadoras']:
            jid = j['id']
            if jid not in agg:
                agg[jid] = {
                    'id': jid,
                    'dorsal': j['dorsal'],
                    'nombre': j['nombre'],
                    'red': 0,
                    'fundamentos': {a: {'pp': 0, 'p': 0, 'eq': 0, 'm': 0, 'mm': 0, 'total': 0} for a in FUNDAMENTOS_SCOUT},
                }
            agg[jid]['red'] += j.get('red', 0)
            for accion, block in j['fundamentos'].items():
                for k in agg[jid]['fundamentos'][accion]:
                    agg[jid]['fundamentos'][accion][k] += block[k]

    players = []
    for row in agg.values():
        fundamentos = {}
        for accion in FUNDAMENTOS_SCOUT:
            c = row['fundamentos'][accion]
            if c['total'] > 0:
                block = _advanced_fundamento_from_counts(c)
                block['accion'] = accion
                block['label'] = FUNDAMENTO_LABELS[accion]
                fundamentos[accion] = block
        tot = {'pp': 0, 'p': 0, 'eq': 0, 'm': 0, 'mm': 0, 'total': 0}
        for block in fundamentos.values():
            for k in tot:
                tot[k] += block[k]
        totales_calidad = _advanced_fundamento_from_counts(tot) if tot['total'] else None
        red = row['red']
        puntos = tot['pp']
        errores = tot['mm'] + red
        players.append({
            'id': row['id'],
            'dorsal': row['dorsal'],
            'nombre': row['nombre'],
            'red': red,
            'fundamentos': fundamentos,
            'totales_calidad': totales_calidad,
            'acciones': tot['total'] + red,
            'puntos': puntos,
            'errores': errores,
            'saldo_binario': puntos - errores,
            'saldo_ponderado': (totales_calidad['saldo_ponderado'] if totales_calidad else 0) - red * 2,
            'efi_ponderada': totales_calidad['eficacia_ponderada'] if totales_calidad else None,
            'efi_binaria': totales_calidad['eficacia_binaria'] if totales_calidad else None,
            **_banquillo_celdas(fundamentos),
            'fundamentos_cols': [
                fundamentos.get(accion) or {
                    'accion': accion, 'label': FUNDAMENTO_LABELS[accion],
                    'pp': 0, 'p': 0, 'eq': 0, 'm': 0, 'mm': 0, 'total': 0, 'vacio': True,
                }
                for accion in FUNDAMENTOS_SCOUT
            ],
        })
    players.sort(key=lambda x: (-(x.get('saldo_ponderado') or 0), -(x.get('puntos') or 0)))
    return players


def _celda_ataque(block):
    if not block or not block.get('total'):
        return '—'
    pp, mm, total = block['pp'], block['mm'], block['total']
    return f'{pp}−{mm}/{total} · {round((pp - mm) / total * 100)}%'


def _celda_recepcion(block):
    if not block or not block.get('total'):
        return '—'
    pos = block['pp'] + block['p']
    total = block['total']
    return f'{pos}/{total} · {round(pos / total * 100)}%'


def _banquillo_celdas(fundamentos):
    fondos = fundamentos or {}
    return {
        'ataque_lectura': _celda_ataque(fondos.get('ATAQUE')),
        'recepcion_lectura': _celda_recepcion(fondos.get('RECEPCION')),
    }


def _n(cantidad, uno, varios):
    return f'{cantidad} {uno if cantidad == 1 else varios}'


def _lectura_item(fundamento, cifra, detalle, total):
    return {
        'fundamento': fundamento,
        'cifra': cifra,
        'detalle': detalle,
        'muestra_pequena': 0 < total < MIN_INTENTOS_NOMBRE,
    }


def lectura_equipo(rows):
    """Una cifra de banquillo por fundamento, siempre con el denominador."""
    items = []
    ataque = _fund_counts(rows, 'ATAQUE')
    if ataque['total']:
        pp, mm, total = ataque['pp'], ataque['mm'], ataque['total']
        items.append(_lectura_item(
            'Ataque',
            f'{round((pp - mm) / total * 100)}%',
            f'{_n(pp, "punto", "puntos")}, {_n(mm, "error", "errores")}, {total} intentos',
            total,
        ))
    recep = _fund_counts(rows, 'RECEPCION')
    if recep['total']:
        pos = recep['pp'] + recep['p']
        total = recep['total']
        items.append(_lectura_item(
            'Recepción',
            f'{round(pos / total * 100)}% positiva',
            f'{pos}/{total} positivas, {_n(recep["pp"], "perfecta", "perfectas")}, {_n(recep["mm"], "error", "errores")}',
            total,
        ))
    saque = _fund_counts(rows, 'SAQUE')
    if saque['total']:
        pp, mm, total = saque['pp'], saque['mm'], saque['total']
        items.append(_lectura_item(
            'Saque',
            _n(pp, 'ace', 'aces'),
            f'{_n(mm, "error", "errores")} en {total} saques · eficacia {round((pp - mm) / total * 100)}%',
            total,
        ))
    bloqueo = _fund_counts(rows, 'BLOQUEO')
    if bloqueo['total']:
        items.append(_lectura_item(
            'Bloqueo',
            _n(bloqueo['pp'], 'punto', 'puntos'),
            f'{_n(bloqueo["mm"], "error", "errores")}, {bloqueo["total"]} toques',
            bloqueo['total'],
        ))
    defensa = _fund_counts(rows, 'DEFENSA')
    if defensa['total']:
        mm, total = defensa['mm'], defensa['total']
        items.append(_lectura_item(
            'Defensa',
            _n(mm, 'error', 'errores'),
            f'de {total} ({round(mm / total * 100)}%)',
            total,
        ))
    col = _fund_counts(rows, 'COLOCACION')
    if col['total']:
        items.append(_lectura_item(
            'Colocación',
            _n(col['mm'], 'error', 'errores'),
            f'en {col["total"]} colocaciones',
            col['total'],
        ))
    return items


def build_advanced_set_report(partido, set_num):
    rows_set = _rows_for(partido, set_num)
    local, rival = calc_set_score(partido, set_num)

    rows_by_jugadora = defaultdict(list)
    for r in rows_set:
        if r['jugadora_id'] is not None:
            rows_by_jugadora[r['jugadora_id']].append(r)

    players = []
    for j in _jugadoras_en_set(partido, set_num):
        row = advanced_player_row(j, rows_by_jugadora.get(j.id, []))
        if row:
            players.append(row)
    players.sort(key=lambda x: (-(x.get('saldo_ponderado') or 0), -(x.get('puntos') or 0)))

    red_equipo = sum(1 for r in rows_set if r['accion'] == 'RED')
    k1 = registro_k1(partido, set_num)
    k0 = registro_k0(partido, set_num)
    merito, err_rival = merito_y_error_rival(partido, set_num)
    score = f'{local}–{rival}'

    return {
        'set_num': set_num,
        'score_local': local,
        'score_rival': rival,
        'score': score,
        'sideout_pct': calc_sideout_pct(partido, set_num),
        'breakpoint_pct': calc_breakpoint_pct(partido, set_num),
        'k1': k1,
        'k0': k0,
        'frase': frase_set(set_num, score, k1, k0, merito, err_rival, local),
        'lectura': lectura_equipo(rows_set),
        'jugadoras': players,
        'totales_equipo': _advanced_totals_row(players),
        'distribucion_equipo': _advanced_team_fundamentos(rows_set),
        'complejos': {
            'k1': _advanced_complex_from_rows(
                rows_set,
                ['RECEPCION', 'COLOCACION', 'ATAQUE'],
                'K1 — Recepción / Colocación / Ataque',
            ),
            'k2': _advanced_complex_from_rows(
                rows_set,
                ['SAQUE', 'BLOQUEO', 'DEFENSA'],
                'K2 — Saque / Bloqueo / Defensa',
            ),
        },
        'red_equipo': red_equipo,
    }


def build_advanced_match_totals(partido, detalle_sets):
    if len(detalle_sets) <= 1:
        return None
    players = _aggregate_advanced_players(detalle_sets)
    sets_local, sets_rival = count_sets_won(partido)
    red_equipo = sum(sd.get('red_equipo', 0) for sd in detalle_sets)
    rows_all = _get_match_rows(partido)
    k1 = registro_k1(partido, None)
    k0 = registro_k0(partido, None)
    merito, err_rival = merito_y_error_rival(partido, None)
    score = f'{sets_local}–{sets_rival}'
    puntos_local = sum(sd.get('score_local') or 0 for sd in detalle_sets)
    return {
        'label': 'TOTAL PARTIDO',
        'score': score,
        'score_local': sets_local,
        'score_rival': sets_rival,
        'jugadoras': players,
        'totales_equipo': _advanced_totals_row(players),
        'red_equipo': red_equipo,
        'sideout_pct': calc_sideout_pct(partido, None),
        'k1': k1,
        'k0': k0,
        'frase': frase_set(None, score, k1, k0, merito, err_rival, puntos_local),
        'lectura': lectura_equipo(rows_all),
        'distribucion_equipo': _advanced_team_fundamentos(rows_all),
        'complejos': {
            'k1': _advanced_complex_from_rows(
                rows_all,
                ['RECEPCION', 'COLOCACION', 'ATAQUE'],
                'K1 — Recepción / Colocación / Ataque',
            ),
            'k2': _advanced_complex_from_rows(
                rows_all,
                ['SAQUE', 'BLOQUEO', 'DEFENSA'],
                'K2 — Saque / Bloqueo / Defensa',
            ),
        },
    }


def build_advanced_report(partido, set_filter='global'):
    """Informe técnico con escala completa de calidad por fundamento."""
    summary = build_match_summary(partido)
    if set_filter == 'global':
        sets_nums = [r['set_num'] for r in summary]
    else:
        try:
            sets_nums = [int(set_filter)]
        except (TypeError, ValueError):
            sets_nums = [r['set_num'] for r in summary]

    detalle_sets = [build_advanced_set_report(partido, s) for s in sets_nums]
    detalle_total = build_advanced_match_totals(partido, detalle_sets) if set_filter == 'global' else None

    resumen_relevante = summary if set_filter == 'global' else [
        r for r in summary if r['set_num'] in sets_nums
    ]

    return {
        'resumen_sets': summary,
        'detalle_sets': detalle_sets,
        'detalle_total': detalle_total,
        'set_filter': set_filter,
        'resumen_totales': {
            'puntos_merito': sum(r['puntos_merito'] for r in resumen_relevante),
            'puntos_err_rival': sum(r['puntos_err_rival'] for r in resumen_relevante),
            'puntos_rival': sum(r['score_rival'] for r in resumen_relevante),
        },
        'fundamentos_orden': list(FUNDAMENTOS_SCOUT),
        'fundamento_labels': FUNDAMENTO_LABELS,
        'fundamentos_meta': [
            {'code': c, 'label': FUNDAMENTO_LABELS[c]} for c in FUNDAMENTOS_SCOUT
        ],
        'calidad_labels': CALIDAD_LABELS,
    }


# Alias explícito: el informe «completo» histórico es el de estadísticas rápidas.
build_quick_report = build_full_report
