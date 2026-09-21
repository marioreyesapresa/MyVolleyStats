from django.contrib import admin
from .models import Equipo, Jugadora, Partido, RegistroEstadistica, RotacionSet, NotaPartido, LineupPreset, Convocatoria, ConvocatoriaJugadora, SesionAsistencia, AsistenciaJugadora

@admin.register(Equipo)
class EquipoAdmin(admin.ModelAdmin):
    list_display = ('nombre', 'categoria', 'temporada', 'entrenador')
    list_filter = ('entrenador', 'categoria')
    search_fields = ('nombre', 'categoria', 'temporada', 'entrenador__username')
    autocomplete_fields = ('entrenador',)

@admin.register(Jugadora)
class JugadoraAdmin(admin.ModelAdmin):
    list_display = ('nombre', 'apellidos', 'dorsal', 'posicion', 'equipo')
    list_filter = ('equipo', 'posicion')
    search_fields = ('nombre', 'apellidos', 'dorsal')

@admin.register(Partido)
class PartidoAdmin(admin.ModelAdmin):
    list_display = ('rival', 'equipo', 'fecha', 'hora', 'local', 'modalidad')
    list_filter = ('equipo', 'local', 'modalidad')
    search_fields = ('rival', 'lugar')

@admin.register(RegistroEstadistica)
class RegistroEstadisticaAdmin(admin.ModelAdmin):
    list_display = ('partido', 'jugadora', 'set_numero', 'accion', 'calidad', 'rotacion_num', 'zona', 'zona_destino')
    list_filter = ('partido', 'set_numero', 'accion', 'rotacion_num')

@admin.register(RotacionSet)
class RotacionSetAdmin(admin.ModelAdmin):
    list_display = ('partido', 'set_numero', 'es_inicial')
    list_filter = ('partido', 'set_numero')

@admin.register(LineupPreset)
class LineupPresetAdmin(admin.ModelAdmin):
    list_display = ('nombre', 'clave', 'equipo', 'orden')
    list_filter = ('clave', 'equipo')


@admin.register(NotaPartido)
class NotaPartidoAdmin(admin.ModelAdmin):
    list_display = ('partido', 'set_numero', 'jugadora', 'texto_corto', 'creado_en')
    list_filter = ('partido', 'set_numero')
    search_fields = ('texto', 'jugadora__nombre', 'partido__rival')

    @admin.display(description='Texto')
    def texto_corto(self, obj):
        return obj.texto[:80] + ('…' if len(obj.texto) > 80 else '')


@admin.register(Convocatoria)
class ConvocatoriaAdmin(admin.ModelAdmin):
    list_display = ('partido', 'actualizado_en')
    search_fields = ('partido__rival', 'partido__equipo__nombre')


@admin.register(ConvocatoriaJugadora)
class ConvocatoriaJugadoraAdmin(admin.ModelAdmin):
    list_display = ('convocatoria', 'jugadora', 'convocada', 'motivo_baja')
    list_filter = ('convocada', 'motivo_baja')


@admin.register(SesionAsistencia)
class SesionAsistenciaAdmin(admin.ModelAdmin):
    list_display = ('equipo', 'fecha', 'actualizado_en')
    list_filter = ('equipo',)
    search_fields = ('equipo__nombre',)


@admin.register(AsistenciaJugadora)
class AsistenciaJugadoraAdmin(admin.ModelAdmin):
    list_display = ('sesion', 'jugadora', 'presente', 'aviso', 'nota')
    list_filter = ('presente', 'aviso')
