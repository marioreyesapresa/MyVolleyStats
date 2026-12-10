"""Reasigna un set anotado en el número equivocado.

Cambiar el botón de la pizarra solo decide dónde se guardan las acciones
nuevas. Las que ya están en el set 5 siguen ahí, y al mirar el set 3
parecen perdidas. Este servicio las mueve de verdad, sin borrarlas.
"""

from django.db import transaction

from ..models import NotaPartido, RegistroEstadistica, RotacionSet
from .informes_cache import invalidar_cache_informes_partido
from .reporting import invalidar_cache_reporting


class MoverSetError(ValueError):
    pass


def mover_estadisticas_de_set(partido, origen, destino):
    """Pasa acciones, notas y rotaciones de `origen` a `destino`.

    Si el destino ya tiene datos, se juntan. No se elimina ningún registro.
    """
    origen = int(origen)
    destino = int(destino)
    if origen == destino:
        raise MoverSetError('El set de origen y el de destino tienen que ser distintos.')

    acciones_qs = RegistroEstadistica.objects.filter(partido=partido, set_numero=origen)
    notas_qs = NotaPartido.objects.filter(partido=partido, set_numero=origen)
    rotaciones_qs = RotacionSet.objects.filter(partido=partido, set_numero=origen)
    if not acciones_qs.exists() and not notas_qs.exists() and not rotaciones_qs.exists():
        raise MoverSetError(f'El set {origen} no tiene estadísticas que mover.')

    with transaction.atomic():
        destino_tiene_inicial = RotacionSet.objects.filter(
            partido=partido, set_numero=destino, es_inicial=True,
        ).exists()
        if destino_tiene_inicial:
            rotaciones_qs.filter(es_inicial=True).update(es_inicial=False)

        n_acciones = acciones_qs.update(set_numero=destino)
        n_notas = notas_qs.update(set_numero=destino)
        n_rotaciones = rotaciones_qs.update(set_numero=destino)
        invalidar_cache_informes_partido(partido.id)
        invalidar_cache_reporting(partido)

    return {
        'origen': origen,
        'destino': destino,
        'acciones': n_acciones,
        'notas': n_notas,
        'rotaciones': n_rotaciones,
    }
