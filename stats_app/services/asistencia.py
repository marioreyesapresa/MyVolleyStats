"""Pasa lista de entreno: un día, todas presentes salvo las que marques."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from stats_app.models import AsistenciaJugadora, Equipo, Jugadora, SesionAsistencia

AVISOS = AsistenciaJugadora.Aviso
_AVISOS_VALIDOS = {c.value for c in AVISOS}

ATAJOS_NOTA = (
    'Lesión',
    'Enfermedad',
    'Estudios',
    'Familiar',
)


@dataclass
class LineaPantalla:
    jugadora: Jugadora
    presente: bool
    aviso: str | None
    nota: str


@dataclass
class DiaSemana:
    fecha: date
    etiqueta: str
    numero: int
    es_hoy: bool
    es_activa: bool
    tiene_lista: bool


@dataclass
class SesionResumen:
    fecha: date
    presentes: int
    total: int


@dataclass
class StatsAsistenciaJugadora:
    sesiones: int
    presentes: int
    faltas: int
    no_aviso: int


class AsistenciaInvalida(ValueError):
    pass


def plantilla_equipo(equipo: Equipo) -> list[Jugadora]:
    return list(equipo.jugadoras.order_by('dorsal', 'nombre', 'apellidos', 'id'))


def sesion_del_dia(equipo: Equipo, fecha: date) -> SesionAsistencia | None:
    return SesionAsistencia.objects.filter(equipo=equipo, fecha=fecha).first()


def lineas_para_pantalla(equipo: Equipo, fecha: date) -> list[LineaPantalla]:
    """Plantilla actual. Sin lista: todas presentes (aún no persistido)."""
    sesion = (
        SesionAsistencia.objects
        .filter(equipo=equipo, fecha=fecha)
        .prefetch_related('lineas')
        .first()
    )
    guardadas = {}
    if sesion is not None:
        guardadas = {linea.jugadora_id: linea for linea in sesion.lineas.all()}
    lineas = []
    for jugadora in plantilla_equipo(equipo):
        existente = guardadas.get(jugadora.id)
        if existente is None:
            lineas.append(LineaPantalla(
                jugadora=jugadora, presente=True, aviso=None, nota='',
            ))
        else:
            lineas.append(LineaPantalla(
                jugadora=jugadora,
                presente=existente.presente,
                aviso=None if existente.presente else existente.aviso,
                nota='' if existente.presente else (existente.nota or ''),
            ))
    return lineas


def _normalizar_linea(item: dict, plantilla_ids: set[int]) -> dict:
    try:
        jugadora_id = int(item.get('jugadora_id'))
    except (TypeError, ValueError):
        raise AsistenciaInvalida('Hay una jugadora no válida en la lista.')
    if jugadora_id not in plantilla_ids:
        raise AsistenciaInvalida('Hay una jugadora que no es de este equipo.')
    presente = bool(item.get('presente'))
    aviso = item.get('aviso') or None
    if aviso == '':
        aviso = None
    nota = (item.get('nota') or '').strip()
    if len(nota) > 160:
        raise AsistenciaInvalida('La nota es demasiado larga.')
    if presente:
        aviso = None
        nota = ''
    else:
        if aviso not in _AVISOS_VALIDOS:
            raise AsistenciaInvalida('Marca si avisó o no en cada falta.')
    return {
        'jugadora_id': jugadora_id,
        'presente': presente,
        'aviso': aviso,
        'nota': nota,
    }


@transaction.atomic
def guardar_asistencia(equipo: Equipo, fecha: date, payload: list[dict]) -> SesionAsistencia:
    plantilla = plantilla_equipo(equipo)
    if not plantilla:
        raise AsistenciaInvalida('Añade jugadoras al equipo antes de pasar lista.')
    plantilla_ids = {j.id for j in plantilla}
    if not payload:
        raise AsistenciaInvalida('La lista está vacía.')

    vistos = set()
    normalizadas = []
    for item in payload:
        linea = _normalizar_linea(item, plantilla_ids)
        if linea['jugadora_id'] in vistos:
            continue
        vistos.add(linea['jugadora_id'])
        normalizadas.append(linea)

    faltan = plantilla_ids - vistos
    if faltan:
        raise AsistenciaInvalida('Faltan jugadoras de la plantilla en la lista.')

    sesion, _ = SesionAsistencia.objects.get_or_create(equipo=equipo, fecha=fecha)
    sesion.lineas.all().delete()
    AsistenciaJugadora.objects.bulk_create([
        AsistenciaJugadora(
            sesion=sesion,
            jugadora_id=linea['jugadora_id'],
            presente=linea['presente'],
            aviso=linea['aviso'],
            nota=linea['nota'],
        )
        for linea in normalizadas
    ])
    sesion.save()
    return sesion


def dias_semana(fecha: date, fechas_con_lista: set[date]) -> list[DiaSemana]:
    hoy = timezone.localdate()
    lunes = fecha - timedelta(days=fecha.weekday())
    etiquetas = ('L', 'M', 'X', 'J', 'V', 'S', 'D')
    dias = []
    for i in range(7):
        dia = lunes + timedelta(days=i)
        dias.append(DiaSemana(
            fecha=dia,
            etiqueta=etiquetas[i],
            numero=dia.day,
            es_hoy=dia == hoy,
            es_activa=dia == fecha,
            tiene_lista=dia in fechas_con_lista,
        ))
    return dias


def fechas_con_lista(equipo: Equipo, desde: date, hasta: date) -> set[date]:
    return set(
        SesionAsistencia.objects
        .filter(equipo=equipo, fecha__gte=desde, fecha__lte=hasta)
        .values_list('fecha', flat=True)
    )


def ultimas_sesiones(equipo: Equipo, limite: int = 8) -> list[SesionResumen]:
    sesiones = list(
        SesionAsistencia.objects
        .filter(equipo=equipo)
        .order_by('-fecha')[:limite]
    )
    if not sesiones:
        return []
    ids = [s.id for s in sesiones]
    por_sesion = {
        row['sesion_id']: row['n']
        for row in AsistenciaJugadora.objects.filter(sesion_id__in=ids, presente=True)
        .values('sesion_id')
        .annotate(n=Count('id'))
    }
    totales = {
        row['sesion_id']: row['n']
        for row in AsistenciaJugadora.objects.filter(sesion_id__in=ids)
        .values('sesion_id')
        .annotate(n=Count('id'))
    }
    return [
        SesionResumen(
            fecha=s.fecha,
            presentes=por_sesion.get(s.id, 0),
            total=totales.get(s.id, 0),
        )
        for s in sesiones
    ]


def stats_asistencia_jugadora(jugadora: Jugadora) -> StatsAsistenciaJugadora:
    lineas = list(
        AsistenciaJugadora.objects
        .filter(jugadora=jugadora, sesion__equipo=jugadora.equipo)
        .only('presente', 'aviso')
    )
    sesiones = len(lineas)
    presentes = sum(1 for l in lineas if l.presente)
    faltas = sesiones - presentes
    no_aviso = sum(1 for l in lineas if not l.presente and l.aviso == AVISOS.NO_AVISO)
    return StatsAsistenciaJugadora(
        sesiones=sesiones,
        presentes=presentes,
        faltas=faltas,
        no_aviso=no_aviso,
    )
