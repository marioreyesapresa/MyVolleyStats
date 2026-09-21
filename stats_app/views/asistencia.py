import json
from datetime import date, timedelta

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404
from django.shortcuts import render, redirect
from django.utils import timezone
from django.views.generic import View

from ..models import Equipo
from ..security import log_intento_acceso_no_autorizado
from ..services.asistencia import (
    ATAJOS_NOTA,
    AVISOS,
    AsistenciaInvalida,
    dias_semana,
    fechas_con_lista,
    guardar_asistencia,
    lineas_para_pantalla,
    sesion_del_dia,
    ultimas_sesiones,
)


def _equipos_del_entrenador(user):
    return list(Equipo.objects.filter(entrenador=user).order_by('nombre', 'id'))


def _equipo_del_entrenador(request, pk):
    try:
        return Equipo.objects.get(pk=pk, entrenador=request.user)
    except Equipo.DoesNotExist:
        log_intento_acceso_no_autorizado(request, 'Equipo', pk)
        raise Http404


def _parsear_fecha(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


class AsistenciaHoyView(LoginRequiredMixin, View):
    template_name = 'stats_app/asistencia.html'

    def get(self, request, equipo_id=None, fecha=None):
        equipos = _equipos_del_entrenador(request.user)
        if not equipos:
            return render(request, self.template_name, {
                'equipos': [],
                'equipo': None,
                'lineas': [],
            })
        if equipo_id is None:
            return redirect('stats_app:asistencia_dia', equipo_id=equipos[0].id, fecha=timezone.localdate().isoformat())
        equipo = _equipo_del_entrenador(request, equipo_id)
        if fecha is None:
            return redirect('stats_app:asistencia_dia', equipo_id=equipo.id, fecha=timezone.localdate().isoformat())
        dia = _parsear_fecha(fecha)
        if dia is None:
            raise Http404
        return self._render(request, equipos, equipo, dia)

    def post(self, request, equipo_id=None, fecha=None):
        equipos = _equipos_del_entrenador(request.user)
        if equipo_id is None:
            return redirect('stats_app:asistencia')
        equipo = _equipo_del_entrenador(request, equipo_id)
        dia = _parsear_fecha(fecha) if fecha else timezone.localdate()
        if fecha and dia is None:
            raise Http404
        if dia is None:
            dia = timezone.localdate()
        raw = request.POST.get('lineas', '[]')
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            messages.error(request, 'No se ha podido leer la lista. Inténtalo de nuevo.')
            return self._render(request, equipos, equipo, dia)
        if not isinstance(payload, list):
            messages.error(request, 'No se ha podido leer la lista. Inténtalo de nuevo.')
            return self._render(request, equipos, equipo, dia)
        try:
            guardar_asistencia(equipo, dia, payload)
        except AsistenciaInvalida as exc:
            messages.error(request, str(exc))
            return self._render(request, equipos, equipo, dia)
        messages.success(request, 'Lista del día guardada.')
        return redirect('stats_app:asistencia_dia', equipo_id=equipo.id, fecha=dia.isoformat())

    def _render(self, request, equipos, equipo, dia):
        lineas = lineas_para_pantalla(equipo, dia)
        lunes = dia - timedelta(days=dia.weekday())
        domingo = lunes + timedelta(days=6)
        con_lista = fechas_con_lista(equipo, lunes, domingo)
        hoy = timezone.localdate()
        return render(request, self.template_name, {
            'equipos': equipos,
            'equipo': equipo,
            'fecha': dia,
            'es_hoy': dia == hoy,
            'ayer': (dia - timedelta(days=1)).isoformat(),
            'manana': (dia + timedelta(days=1)).isoformat(),
            'lineas': lineas,
            'avisos': AVISOS.choices,
            'atajos': ATAJOS_NOTA,
            'tiene_lista': sesion_del_dia(equipo, dia) is not None,
            'semana': dias_semana(dia, con_lista),
            'recientes': ultimas_sesiones(equipo),
        })
