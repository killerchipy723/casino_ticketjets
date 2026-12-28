from extensions import db
from datetime import datetime
from werkzeug.security import generate_password_hash, check_password_hash

# --- TABLA INTERMEDIA: VENDEDORES HABILITADOS EN EVENTOS ---
eventos_vendedores = db.Table(
    'eventos_vendedores',
    db.Column('evento_id', db.Integer, db.ForeignKey('eventos.id'), primary_key=True),
    db.Column('usuario_id', db.Integer, db.ForeignKey('usuarios.id'), primary_key=True)
)


# --- MODELO DE EVENTOS (FIESTAS / NOCHES) ---
class Evento(db.Model):
    __tablename__ = 'eventos'
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(150), nullable=False)
    fecha_inicio = db.Column(db.DateTime, nullable=False)
    fecha_fin = db.Column(db.DateTime, nullable=False)
    estado = db.Column(db.String(20), default='activo')
    es_evento_actual = db.Column(db.Boolean, default=False)
    imagen_flyer = db.Column(db.String(255), nullable=True)
    rrpp_todos = db.Column(db.Boolean, default=False, nullable=False)

    # Relaciones de Ticketing VIP
    tickets = db.relationship('TicketQR', backref='evento', lazy=True, cascade="all, delete-orphan")
    vendedores_asignados = db.relationship(
        'Usuario',
        secondary=eventos_vendedores,
        backref=db.backref('eventos_asignados', lazy='dynamic')
    )

    # Relaciones de la Ruleta (Preservados)
    premios = db.relationship('Premio', backref='evento', lazy=True, cascade="all, delete-orphan")
    ganadores = db.relationship('Ganador', backref='evento', lazy=True, cascade="all, delete-orphan")

    def esta_vigente(self):
        ahora = datetime.now()
        return self.estado == 'activo' and self.fecha_inicio <= ahora <= self.fecha_fin


# --- MODELOS DE LA RULETA (Preservados para futuros eventos) ---
class Premio(db.Model):
    __tablename__ = 'premios'
    id = db.Column(db.Integer, primary_key=True)
    evento_id = db.Column(db.Integer, db.ForeignKey('eventos.id'), nullable=False)
    titulo = db.Column(db.String(100), nullable=False)
    probabilidad = db.Column(db.Integer, nullable=False, default=10)
    es_joker = db.Column(db.Boolean, default=False)
    activo = db.Column(db.Boolean, default=True)


class Ganador(db.Model):
    __tablename__ = 'ganadores'
    id = db.Column(db.Integer, primary_key=True)
    evento_id = db.Column(db.Integer, db.ForeignKey('eventos.id'), nullable=False)
    nombre = db.Column(db.String(100), nullable=False)
    telefono = db.Column(db.String(30), nullable=False)
    premio = db.Column(db.String(100), nullable=False)
    codigo_ticket = db.Column(db.String(50), unique=True, nullable=False)
    fecha = db.Column(db.DateTime, default=datetime.now)
    reclamado = db.Column(db.Boolean, default=False)


# --- SISTEMA DE RRPP Y USUARIOS ---
class Usuario(db.Model):
    __tablename__ = 'usuarios'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    nombre_completo = db.Column(db.String(100), nullable=False)
    rol = db.Column(db.String(20), nullable=False, default='rrpp')
    activo = db.Column(db.Boolean, default=True)

    tickets = db.relationship('TicketQR', backref='vendedor', lazy=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


# --- TICKETING VIP CON VINCULACIÓN A EVENTO ---
class TicketQR(db.Model):
    __tablename__ = 'tickets_qr'
    id = db.Column(db.Integer, primary_key=True)
    codigo_qr = db.Column(db.String(50), unique=True, nullable=False, index=True)
    vendedor_id = db.Column(db.Integer, db.ForeignKey('usuarios.id'), nullable=False)
    evento_id = db.Column(db.Integer, db.ForeignKey('eventos.id'), nullable=False)

    titular_nombre = db.Column(db.String(100), nullable=False)
    titular_dni = db.Column(db.String(20), nullable=False)
    titular_whatsapp = db.Column(db.String(30), nullable=False)

    total_entradas = db.Column(db.Integer, nullable=False, default=1)
    entradas_usadas = db.Column(db.Integer, nullable=False, default=0)
    estado = db.Column(db.String(20), nullable=False, default='pendiente')
    es_cortesia = db.Column(db.Boolean, default=False)

    fecha_creacion = db.Column(db.DateTime, default=datetime.now)
    historial = db.relationship('HistorialCanje', backref='ticket', lazy=True, cascade="all, delete-orphan")

    def actualizar_estado(self):
        if self.estado == 'anulado':
            return

        if not self.es_cortesia and self.evento and datetime.now() > self.evento.fecha_fin:
            self.estado = 'vencido'
        elif self.entradas_usadas == 0:
            self.estado = 'pendiente'
        elif 0 < self.entradas_usadas < self.total_entradas:
            self.estado = 'parcial'
        else:
            self.estado = 'canjeado'


class HistorialCanje(db.Model):
    __tablename__ = 'historial_canjes'
    id = db.Column(db.Integer, primary_key=True)
    ticket_id = db.Column(db.Integer, db.ForeignKey('tickets_qr.id'), nullable=False)
    entradas_ingresadas = db.Column(db.Integer, nullable=False)
    validador_id = db.Column(db.Integer, db.ForeignKey('usuarios.id'), nullable=False)
    fecha_canje = db.Column(db.DateTime, default=datetime.now)


# --- MÓDULO DE FIDELIZACIÓN Y CLIENTES ---
class Cliente(db.Model):
    __tablename__ = 'clientes'
    id = db.Column(db.Integer, primary_key=True)
    nombre_completo = db.Column(db.String(100), nullable=False)
    dni = db.Column(db.String(20), unique=True, nullable=False, index=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    telefono_whatsapp = db.Column(db.String(30), nullable=False)
    fecha_nacimiento = db.Column(db.Date, nullable=False)
    foto_selfie = db.Column(db.String(255), nullable=True)
    codigo_membresia = db.Column(db.String(50), unique=True, nullable=False)
    puntos = db.Column(db.Integer, default=0)
    acepto_terminos = db.Column(db.Boolean, default=True, nullable=False)
    qr_inhabilitado = db.Column(db.Boolean, default=False, nullable=False)
    inhabilitado_hasta = db.Column(db.DateTime, nullable=True)
    motivo_inhabilitacion = db.Column(db.String(200), nullable=True)
    fecha_registro = db.Column(db.DateTime, default=datetime.now)

    invitados = db.relationship('InvitadoCumpleanios', backref='cumpleanero', lazy=True, cascade="all, delete-orphan")
    beneficios = db.relationship('BeneficioPasaporte', backref='cliente', lazy=True, cascade="all, delete-orphan")


class InvitadoCumpleanios(db.Model):
    __tablename__ = 'invitados_cumpleanios'
    id = db.Column(db.Integer, primary_key=True)
    cumpleanero_id = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=False)
    evento_id = db.Column(db.Integer, db.ForeignKey('eventos.id'), nullable=True)
    nombre_completo = db.Column(db.String(100), nullable=False)
    dni = db.Column(db.String(20), nullable=False)
    ingresado = db.Column(db.Boolean, default=False)
    fecha_ingreso = db.Column(db.DateTime, nullable=True)


class BeneficioPasaporte(db.Model):
    __tablename__ = 'beneficios_pasaporte'
    id = db.Column(db.Integer, primary_key=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=False)
    titulo = db.Column(db.String(100), nullable=False)
    codigo_beneficio = db.Column(db.String(50), unique=True, nullable=False)
    estado = db.Column(db.String(20), default='disponible')
    fecha_vencimiento = db.Column(db.DateTime, nullable=True)
    fecha_canje = db.Column(db.DateTime, nullable=True)


# --- SECCIÓN CUMPLEAÑOS ---
class CumpleanosConfig(db.Model):
    __tablename__ = 'cumpleanos_config'
    id = db.Column(db.Integer, primary_key=True)
    evento_id = db.Column(db.Integer, nullable=False)
    fecha_inicio_cumple = db.Column(db.Date, nullable=False)
    fecha_fin_cumple = db.Column(db.Date, nullable=False)
    limite_amigos = db.Column(db.Integer, nullable=False, default=5)
    vence_el = db.Column(db.DateTime, nullable=False)
    activo = db.Column(db.Boolean, nullable=False, default=True)
    creado_en = db.Column(db.DateTime, default=datetime.utcnow)


class CumpleanosRegistro(db.Model):
    __tablename__ = 'cumpleanos_registro'
    id = db.Column(db.Integer, primary_key=True)
    config_id = db.Column(db.Integer, db.ForeignKey('cumpleanos_config.id'), nullable=False)
    evento_id = db.Column(db.Integer, nullable=False)
    dni = db.Column(db.String(20), nullable=False)
    nombre_completo = db.Column(db.String(120), nullable=False)
    fecha_nacimiento = db.Column(db.Date, nullable=False)
    telefono = db.Column(db.String(30))
    email = db.Column(db.String(120))
    codigo_qr = db.Column(db.String(64), unique=True, nullable=False)
    cumpleaniero_ingreso = db.Column(db.Boolean, default=False)
    fecha_ingreso_cumpleaniero = db.Column(db.DateTime)
    creado_en = db.Column(db.DateTime, default=datetime.utcnow)

    amigos = db.relationship('CumpleanosAmigo', backref='registro', cascade='all, delete-orphan', lazy=True)


class CumpleanosAmigo(db.Model):
    __tablename__ = 'cumpleanos_amigo'
    id = db.Column(db.Integer, primary_key=True)
    registro_id = db.Column(db.Integer, db.ForeignKey('cumpleanos_registro.id'), nullable=False)
    nombre_completo = db.Column(db.String(120), nullable=False)
    dni = db.Column(db.String(20))
    ingresado = db.Column(db.Boolean, default=False)
    fecha_ingreso = db.Column(db.DateTime)


# --- MODELO PARA FIDELIZACIÓN: REGISTRO Y ESCANEO ---
class HistorialFidelizacion(db.Model):
    __tablename__ = 'historial_fidelizacion'
    id = db.Column(db.Integer, primary_key=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=False, index=True)
    beneficio_id = db.Column(db.Integer, db.ForeignKey('beneficios_pasaporte.id'), nullable=True)
    evento_id = db.Column(db.Integer, db.ForeignKey('eventos.id'), nullable=True)
    operador_id = db.Column(db.Integer, db.ForeignKey('usuarios.id'), nullable=True)

    codigo_escaneado = db.Column(db.String(60), nullable=False)
    tipo_lectura = db.Column(db.String(30), nullable=False, default='ingreso_socio')
    detalle = db.Column(db.String(200), nullable=True)
    fecha_registro = db.Column(db.DateTime, default=datetime.now, index=True)

    cliente = db.relationship(
        'Cliente',
        backref=db.backref('historial_accesos', lazy=True, order_by='HistorialFidelizacion.fecha_registro.desc()')
    )
    beneficio = db.relationship('BeneficioPasaporte', backref=db.backref('movimientos', lazy=True))
    evento = db.relationship('Evento', backref=db.backref('accesos_fidelizacion', lazy=True))


# --- PASE VIP POR LISTA DE AMIGOS (INDEPENDIENTE DE CUMPLEAÑOS) ---
class ListaAmigosPase(db.Model):
    __tablename__ = 'lista_amigos_pases'
    id = db.Column(db.Integer, primary_key=True)
    evento_id = db.Column(db.Integer, db.ForeignKey('eventos.id'), nullable=True)
    titular_nombre = db.Column(db.String(120), nullable=False)
    titular_dni = db.Column(db.String(20), nullable=False, index=True)
    titular_whatsapp = db.Column(db.String(30), nullable=False)
    codigo_qr = db.Column(db.String(64), unique=True, nullable=False, index=True)
    valido_hasta = db.Column(db.DateTime, nullable=False)
    fecha_creacion = db.Column(db.DateTime, default=datetime.now)

    evento = db.relationship('Evento', backref=db.backref('listas_amigos', lazy=True))
    amigos = db.relationship(
        'ListaAmigoInvitado',
        backref='pase',
        cascade='all, delete-orphan',
        lazy=True,
        order_by='ListaAmigoInvitado.id.asc()'
    )


class ListaAmigoInvitado(db.Model):
    __tablename__ = 'lista_amigos_invitados'
    id = db.Column(db.Integer, primary_key=True)
    pase_id = db.Column(db.Integer, db.ForeignKey('lista_amigos_pases.id'), nullable=False)
    nombre_completo = db.Column(db.String(120), nullable=False)
    ingresado = db.Column(db.Boolean, default=False, nullable=False)
    fecha_ingreso = db.Column(db.DateTime, nullable=True)



