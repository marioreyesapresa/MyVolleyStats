from django.conf import settings
from django.db import models

class Equipo(models.Model):
    entrenador = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='equipos',
        verbose_name="Entrenador",
        help_text="Usuario propietario del equipo. Garantiza el aislamiento de datos entre entrenadores.",
    )
    nombre = models.CharField(max_length=100, verbose_name="Nombre del Equipo")
    temporada = models.CharField(max_length=50, verbose_name="Temporada (ej. 2025/2026)")
    CATEGORIAS_CHOICES = [
        ('BENJAMIN', 'Benjamín'),
        ('ALEVIN', 'Alevín'),
        ('INFANTIL', 'Infantil'),
        ('CADETE', 'Cadete'),
        ('JUVENIL', 'Juvenil'),
        ('JUNIOR', 'Junior'),
        ('SENIOR', 'Senior'),
    ]
    categoria = models.CharField(max_length=20, choices=CATEGORIAS_CHOICES, default='SENIOR', verbose_name="Categoría")
    entrenador_principal = models.CharField(max_length=100, blank=True, null=True, verbose_name="Entrenador Principal")

    def __str__(self):
        return f"{self.nombre} ({self.temporada})"

    class Meta:
        verbose_name = "Equipo"
        verbose_name_plural = "Equipos"

class Jugadora(models.Model):
    POSICIONES = [
        ('COLOCADORA', 'Colocadora'),
        ('OPUESTA', 'Opuesta'),
        ('CENTRAL', 'Central'),
        ('RECEPTORA', 'Receptora'),
        ('LIBERO', 'Líbero'),
    ]
    equipo = models.ForeignKey(Equipo, on_delete=models.CASCADE, related_name='jugadoras', verbose_name="Equipo")
    dorsal = models.PositiveIntegerField(blank=True, null=True, verbose_name="Dorsal")
    nombre = models.CharField(max_length=100, verbose_name="Nombre")
    apellidos = models.CharField(max_length=150, verbose_name="Apellidos")
    posicion = models.CharField(max_length=20, choices=POSICIONES, blank=True, null=True, verbose_name="Posición")
    fecha_nacimiento = models.DateField(verbose_name="Fecha de Nacimiento", blank=True, null=True)

    def __str__(self):
        return f"{self.nombre} {self.apellidos} - Dorsal: {self.dorsal if self.dorsal else 'N/A'}"

    class Meta:
        verbose_name = "Jugadora"
        verbose_name_plural = "Jugadoras"

class Partido(models.Model):
    equipo = models.ForeignKey(Equipo, on_delete=models.CASCADE, related_name='partidos', verbose_name="Equipo")
    fecha = models.DateField(verbose_name="Fecha del Partido")
    hora = models.TimeField(verbose_name="Hora del Partido")
    rival = models.CharField(max_length=150, verbose_name="Rival")
    local = models.BooleanField(default=True, verbose_name="¿Juega como Local?")
    lugar = models.CharField(max_length=200, verbose_name="Lugar/Pabellón")
    MODALIDADES = [
        ('VOLEY', 'Voleibol 6x6'),
        ('MINIVOLEY', 'Minivoley 4x4'),
    ]
    modalidad = models.CharField(max_length=15, choices=MODALIDADES, default='VOLEY', verbose_name="Modalidad")
    finalizado = models.BooleanField(default=False, verbose_name="Finalizado")

    # ── Configuración de reglas del set (editable desde Ajustes) ───────────
    puntos_por_set = models.PositiveIntegerField(default=25, verbose_name="Puntos por set")
    puntos_set_decisivo = models.PositiveIntegerField(default=15, verbose_name="Puntos del set decisivo")
    sets_para_ganar = models.PositiveIntegerField(default=3, verbose_name="Sets para ganar el partido")

    # ── Caché del PDF del informe completo (solo partidos finalizados) ─────
    # Un partido finalizado es un registro histórico que no cambia, así que
    # regenerar el PDF (xhtml2pdf) en cada descarga es trabajo desperdiciado.
    # Se guarda el PDF ya renderizado directamente en BD (no en disco local:
    # Cloud Run tiene el filesystem efímero y puede repartir peticiones entre
    # varias instancias, así que un fichero guardado en una no estaría
    # disponible en las demás; Postgres es el único almacén compartido que
    # ya existe sin añadir infraestructura nueva). Se invalida solo comparando
    # el número de registros de estadística: si no coincide con el que había
    # al generar la caché, los datos cambiaron (alta/baja de una acción) y se
    # regenera de forma transparente en la siguiente petición.
    informe_pdf_cache = models.BinaryField(null=True, blank=True, editable=False)
    informe_pdf_cache_num_registros = models.PositiveIntegerField(null=True, blank=True, editable=False)
    informe_pdf_cache_generado_en = models.DateTimeField(null=True, blank=True, editable=False)

    # Caché del PDF del informe avanzado (misma lógica que informe_pdf_cache).
    informe_avanzado_pdf_cache = models.BinaryField(null=True, blank=True, editable=False)
    informe_avanzado_pdf_cache_num_registros = models.PositiveIntegerField(null=True, blank=True, editable=False)
    informe_avanzado_pdf_cache_generado_en = models.DateTimeField(null=True, blank=True, editable=False)

    def __str__(self):
        return f"{self.equipo.nombre} vs {self.rival} ({self.fecha} {self.hora})"

    @property
    def set_decisivo_numero(self):
        """Número de set que se juega con el límite de puntos reducido (p.ej. 5º en un mejor de 5 sets)."""
        return (self.sets_para_ganar * 2) - 1

    def limite_puntos_set(self, set_numero):
        return self.puntos_set_decisivo if int(set_numero) == self.set_decisivo_numero else self.puntos_por_set

    class Meta:
        verbose_name = "Partido"
        verbose_name_plural = "Partidos"
        ordering = ['-fecha', '-hora']

class RegistroEstadistica(models.Model):
    ACCIONES = [
        ('SAQUE', 'Saque'),
        ('RECEPCION', 'Recepción'),
        ('COLOCACION', 'Colocación'),
        ('ATAQUE', 'Ataque'),
        ('BLOQUEO', 'Bloqueo'),
        ('DEFENSA', 'Defensa'),
        ('ERROR_RIVAL', 'Error del Rival'),
        ('PUNTO_RIVAL', 'Punto del Rival'),
        ('SUSTITUCION', 'Sustitución'),
        ('RED', 'Red'),
        ('AJUSTE_MARCADOR', 'Ajuste de marcador'),
    ]
    CALIDADES = [
        ('++', '++'),
        ('+', '+'),
        ('=', '='),
        ('-', '-'),
        ('--', '--'),
    ]
    FASES = [
        ('K1', 'K1 (Recepción/Ataque)'),
        ('K2', 'K2 (Saque/Defensa)'),
    ]

    partido = models.ForeignKey(Partido, on_delete=models.CASCADE, related_name='estadisticas')
    jugadora = models.ForeignKey(Jugadora, on_delete=models.CASCADE, related_name='estadisticas', null=True, blank=True)
    set_numero = models.PositiveIntegerField(default=1)
    tipo_fase = models.CharField(max_length=5, choices=FASES)
    accion = models.CharField(max_length=20, choices=ACCIONES)
    calidad = models.CharField(max_length=2, choices=CALIDADES, blank=True, null=True)
    rotacion_num = models.PositiveIntegerField(default=1, verbose_name="Rotación Activa")
    zona = models.PositiveSmallIntegerField(
        blank=True, null=True, verbose_name="Zona del campo",
        help_text="Zona de la pista (1-6) desde la que se ejecutó la acción en Modo "
                   "Rápido. Nulo para acciones sin zona propia (Colocación, líbero, "
                   "Modo Avanzado, puntos de rival, etc.).",
    )
    zona_destino = models.PositiveSmallIntegerField(
        blank=True, null=True, verbose_name="Zona destino",
        help_text="Zona del campo rival (1-6, numeración FIVB) hacia la que fue "
                   "el saque o ataque. Nulo si no se registró destino (preferencia "
                   "apagada, Sin destino, u otras acciones).",
    )
    fecha_registro = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.partido} - {self.jugadora} - {self.accion}"

    class Meta:
        verbose_name = "Registro de Estadística"
        verbose_name_plural = "Registros de Estadísticas"
        indexes = [
            models.Index(fields=['partido', 'set_numero'], name='statsapp_reg_partido_set_idx'),
        ]

class RotacionSet(models.Model):
    partido = models.ForeignKey(Partido, on_delete=models.CASCADE, related_name='rotaciones')
    set_numero = models.PositiveIntegerField(default=1)
    
    pos1 = models.ForeignKey(Jugadora, on_delete=models.SET_NULL, null=True, blank=True, related_name='pos1_rotaciones', verbose_name="Zona 1 (Saque)")
    pos2 = models.ForeignKey(Jugadora, on_delete=models.SET_NULL, null=True, blank=True, related_name='pos2_rotaciones', verbose_name="Zona 2")
    pos3 = models.ForeignKey(Jugadora, on_delete=models.SET_NULL, null=True, blank=True, related_name='pos3_rotaciones', verbose_name="Zona 3")
    pos4 = models.ForeignKey(Jugadora, on_delete=models.SET_NULL, null=True, blank=True, related_name='pos4_rotaciones', verbose_name="Zona 4")
    pos5 = models.ForeignKey(Jugadora, on_delete=models.SET_NULL, null=True, blank=True, related_name='pos5_rotaciones', verbose_name="Zona 5")
    pos6 = models.ForeignKey(Jugadora, on_delete=models.SET_NULL, null=True, blank=True, related_name='pos6_rotaciones', verbose_name="Zona 6")
    libero1 = models.ForeignKey(Jugadora, on_delete=models.SET_NULL, null=True, blank=True, related_name='libero1_rotaciones', verbose_name="Líbero 1")
    libero2 = models.ForeignKey(Jugadora, on_delete=models.SET_NULL, null=True, blank=True, related_name='libero2_rotaciones', verbose_name="Líbero 2")

    es_inicial = models.BooleanField(default=False)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    def __str__(self):
        tipo = "Inicial" if self.es_inicial else "Actual"
        return f"{self.partido} - Set {self.set_numero} ({tipo})"

    class Meta:
        verbose_name = "Rotación de Set"
        verbose_name_plural = "Rotaciones de Sets"


class LineupPreset(models.Model):
    """Alineación reutilizable por equipo (Titular / Alineación B)."""

    class Clave(models.TextChoices):
        TITULAR = 'TITULAR', 'Titular'
        ALINEACION_B = 'ALINEACION_B', 'Alineación B'

    ORDEN_POR_CLAVE = {
        Clave.TITULAR: 0,
        Clave.ALINEACION_B: 1,
    }

    equipo = models.ForeignKey(
        Equipo, on_delete=models.CASCADE, related_name='lineup_presets',
        verbose_name="Equipo",
    )
    clave = models.CharField(max_length=20, choices=Clave.choices, verbose_name="Clave")
    nombre = models.CharField(max_length=80, verbose_name="Nombre")
    orden = models.PositiveSmallIntegerField(default=0, verbose_name="Orden")
    pos1 = models.ForeignKey(
        Jugadora, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='pos1_presets', verbose_name="Zona 1 (Saque)",
    )
    pos2 = models.ForeignKey(
        Jugadora, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='pos2_presets', verbose_name="Zona 2",
    )
    pos3 = models.ForeignKey(
        Jugadora, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='pos3_presets', verbose_name="Zona 3",
    )
    pos4 = models.ForeignKey(
        Jugadora, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='pos4_presets', verbose_name="Zona 4",
    )
    pos5 = models.ForeignKey(
        Jugadora, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='pos5_presets', verbose_name="Zona 5",
    )
    pos6 = models.ForeignKey(
        Jugadora, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='pos6_presets', verbose_name="Zona 6",
    )
    libero1 = models.ForeignKey(
        Jugadora, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='libero1_presets', verbose_name="Líbero 1",
    )
    libero2 = models.ForeignKey(
        Jugadora, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='libero2_presets', verbose_name="Líbero 2",
    )
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.equipo.nombre} — {self.nombre}"

    class Meta:
        verbose_name = "Plantilla de alineación"
        verbose_name_plural = "Plantillas de alineación"
        constraints = [
            models.UniqueConstraint(fields=['equipo', 'clave'], name='uniq_lineup_preset_equipo_clave'),
        ]
        ordering = ['orden', 'id']


class NotaPartido(models.Model):
    """Observación libre del entrenador durante o tras un partido."""

    partido = models.ForeignKey(
        Partido, on_delete=models.CASCADE, related_name='notas', verbose_name="Partido",
    )
    jugadora = models.ForeignKey(
        Jugadora, on_delete=models.CASCADE, null=True, blank=True,
        related_name='notas_partido', verbose_name="Jugadora",
        help_text="Vacío = nota general del partido.",
    )
    set_numero = models.PositiveIntegerField(default=1, verbose_name="Set")
    texto = models.TextField(max_length=2000, verbose_name="Texto")
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    def __str__(self):
        destino = f"#{self.jugadora.dorsal}" if self.jugadora_id else "General"
        return f"{self.partido} · Set {self.set_numero} · {destino}"

    class Meta:
        verbose_name = "Nota de partido"
        verbose_name_plural = "Notas de partido"
        ordering = ['-creado_en']
        indexes = [
            models.Index(fields=['partido', 'set_numero'], name='statsapp_nota_partido_set_idx'),
        ]


class Convocatoria(models.Model):
    """Lista de convocadas de un partido. No se crea al dar de alta el cruce."""

    partido = models.OneToOneField(
        Partido, on_delete=models.CASCADE, related_name='convocatoria',
        verbose_name="Partido",
    )
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Convocatoria {self.partido}"

    class Meta:
        verbose_name = "Convocatoria"
        verbose_name_plural = "Convocatorias"


class ConvocatoriaJugadora(models.Model):
    """Sí/no de cada jugadora en una lista, con motivo si no va."""

    class MotivoBaja(models.TextChoices):
        LESION = 'LESION', 'Lesión'
        ENFERMEDAD = 'ENFERMEDAD', 'Enfermedad'
        ESTUDIOS = 'ESTUDIOS', 'Estudios'
        VIAJE = 'VIAJE', 'Viaje'
        SANCION = 'SANCION', 'Sanción'
        ROTACION = 'ROTACION', 'Rotación'
        DECISION_TECNICA = 'DECISION_TECNICA', 'Decisión técnica'
        OTRO = 'OTRO', 'Otro'

    convocatoria = models.ForeignKey(
        Convocatoria, on_delete=models.CASCADE, related_name='lineas',
        verbose_name="Convocatoria",
    )
    jugadora = models.ForeignKey(
        Jugadora, on_delete=models.CASCADE, related_name='lineas_convocatoria',
        verbose_name="Jugadora",
    )
    convocada = models.BooleanField(default=True, verbose_name="Convocada")
    motivo_baja = models.CharField(
        max_length=20, choices=MotivoBaja.choices, blank=True, null=True,
        verbose_name="Motivo de baja",
    )

    def __str__(self):
        estado = 'Va' if self.convocada else f'No va ({self.get_motivo_baja_display() or "—"})'
        return f"{self.jugadora} · {estado}"

    class Meta:
        verbose_name = "Jugadora en convocatoria"
        verbose_name_plural = "Jugadoras en convocatoria"
        constraints = [
            models.UniqueConstraint(
                fields=['convocatoria', 'jugadora'],
                name='uniq_convocatoria_jugadora',
            ),
        ]


class SesionAsistencia(models.Model):
    """Pasa lista de un día de entreno. No se crea hasta que se guarda."""

    equipo = models.ForeignKey(
        Equipo, on_delete=models.CASCADE, related_name='sesiones_asistencia',
        verbose_name="Equipo",
    )
    fecha = models.DateField(verbose_name="Fecha")
    creado_en = models.DateTimeField(auto_now_add=True)
    actualizado_en = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Asistencia {self.equipo} · {self.fecha}"

    class Meta:
        verbose_name = "Sesión de asistencia"
        verbose_name_plural = "Sesiones de asistencia"
        constraints = [
            models.UniqueConstraint(
                fields=['equipo', 'fecha'],
                name='uniq_asistencia_equipo_fecha',
            ),
        ]
        ordering = ['-fecha']


class AsistenciaJugadora(models.Model):
    """Presente o falta en una sesión, con aviso y nota si no está."""

    class Aviso(models.TextChoices):
        AVISO = 'AVISO', 'Avisó'
        NO_AVISO = 'NO_AVISO', 'No avisó'

    sesion = models.ForeignKey(
        SesionAsistencia, on_delete=models.CASCADE, related_name='lineas',
        verbose_name="Sesión",
    )
    jugadora = models.ForeignKey(
        Jugadora, on_delete=models.CASCADE, related_name='lineas_asistencia',
        verbose_name="Jugadora",
    )
    presente = models.BooleanField(default=True, verbose_name="Presente")
    aviso = models.CharField(
        max_length=12, choices=Aviso.choices, blank=True, null=True,
        verbose_name="Aviso",
    )
    nota = models.CharField(max_length=160, blank=True, default='', verbose_name="Nota")

    def __str__(self):
        if self.presente:
            estado = 'Presente'
        else:
            estado = self.get_aviso_display() or 'Falta'
        return f"{self.jugadora} · {estado}"

    class Meta:
        verbose_name = "Asistencia de jugadora"
        verbose_name_plural = "Asistencias de jugadoras"
        constraints = [
            models.UniqueConstraint(
                fields=['sesion', 'jugadora'],
                name='uniq_asistencia_sesion_jugadora',
            ),
        ]
