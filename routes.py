from flask import render_template, request, redirect, url_for, flash, session, jsonify, send_file, current_app, abort
from extensions import db, mail
from models import (
    Evento, Cliente, Premio, Ganador, Usuario, TicketQR,
    HistorialCanje, BeneficioPasaporte, InvitadoCumpleanios,
    CumpleanosConfig, CumpleanosRegistro, CumpleanosAmigo,
    HistorialFidelizacion, ListaAmigosPase, ListaAmigoInvitado
)
from datetime import datetime, timedelta, date, time
from functools import wraps
import random
import urllib.parse
import uuid
import io
import base64
import qrcode
from sqlalchemy import func
from reportlab.lib.pagesizes import letter, A4, landscape
from reportlab.pdfgen import canvas
from reportlab.lib import colors
from reportlab.lib.utils import ImageReader
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from werkzeug.utils import secure_filename
import os
import threading
from flask_mail import Message
from zoneinfo import ZoneInfo

UPLOAD_FOLDER_SELFIES = os.path.join('static', 'uploads', 'selfies')
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp'}

TZ_AR = ZoneInfo("America/Argentina/Buenos_Aires")


def ahora_argentina():
    """Devuelve datetime naive en hora real de Argentina para comparar con BD."""
    return datetime.now(TZ_AR).replace(tzinfo=None)


# ----------------------- FUNCIÓN DE VERIFICACIÓN SI EL EVENTO ESTÁ VENCIDO -----------------------
def evento_esta_vencido(evento):
    """Verifica si un evento ya superó su fecha/hora de cierre usando la hora de Argentina."""
    if not evento:
        return True, "No se encontró el evento."

    ahora = ahora_argentina()

    # 1. Comprobación si el modelo tiene datetime de vencimiento (ej: vence_el / fecha_fin)
    for campo in ("vence_el", "fecha_fin", "cierre_el"):
        dt_val = getattr(evento, campo, None)
        if isinstance(dt_val, datetime):
            if ahora > dt_val:
                return True, f"El evento '{evento.nombre}' venció el {dt_val.strftime('%d/%m/%Y %H:%M')}."
            return False, ""
        elif isinstance(dt_val, date):
            cierre_dia = datetime.combine(dt_val, time(23, 59, 59))
            if ahora > cierre_dia:
                return True, f"El evento '{evento.nombre}' venció el {dt_val.strftime('%d/%m/%Y')}."
            return False, ""

    # 2. Comprobación si tiene fecha_evento (date) y opcionalmente hora_fin / hora_cierre
    fecha_ev = getattr(evento, "fecha_evento", None) or getattr(evento, "fecha", None)
    if fecha_ev:
        if isinstance(fecha_ev, datetime):
            fecha_ev_date = fecha_ev.date()
        else:
            fecha_ev_date = fecha_ev

        hora_cierre = getattr(evento, "hora_fin", None) or getattr(evento, "hora_cierre", None)
        if isinstance(hora_cierre, time):
            cierre_dt = datetime.combine(fecha_ev_date, hora_cierre)
        else:
            cierre_dt = datetime.combine(fecha_ev_date, time(23, 59, 59))

        if ahora > cierre_dt:
            return True, f"El evento '{evento.nombre}' ya finalizó ({cierre_dt.strftime('%d/%m/%Y %H:%M')})."

    return False, ""


def rrpp_habilitado_en_evento(usuario_id, evento):
    """Verifica si un RRPP está habilitado para emitir QR en el evento indicado."""
    if not evento or evento.estado != 'activo':
        return False
    if getattr(evento, 'rrpp_todos', False):
        return True
    return any(u.id == usuario_id for u in evento.vendedores_asignados)


def cumple_en_rango(fecha_nac, fecha_inicio, fecha_fin):
    """Compara mes-día (MM-DD) manejando rangos que cruzan de año (ej. dic -> ene)."""
    md_nac = (fecha_nac.month, fecha_nac.day)
    md_ini = (fecha_inicio.month, fecha_inicio.day)
    md_fin = (fecha_fin.month, fecha_fin.day)

    if md_ini <= md_fin:
        return md_ini <= md_nac <= md_fin
    else:
        return md_nac >= md_ini or md_nac <= md_fin


def archivo_permitido(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


# --- HELPERS DE RESUMEN RRPP Y EVENTOS ---
def _calcular_resumen_rrpp_por_evento(evento_param):
    """Calcula tickets, resumen por RRPP y totales generales según el filtro de evento."""
    evento_param = (evento_param or '').strip()
    eventos = Evento.query.order_by(Evento.fecha_inicio.desc()).all()
    evento_activo = Evento.query.filter_by(es_evento_actual=True, estado='activo').first()

    evento_seleccionado = None
    if evento_param == 'todos':
        evento_id_filtro = 'todos'
        etiqueta_evento = 'Todos los eventos'
        tickets = TicketQR.query.order_by(TicketQR.fecha_creacion.desc()).all()
    elif evento_param.isdigit():
        evento_id_filtro = int(evento_param)
        evento_seleccionado = Evento.query.get(evento_id_filtro)
        etiqueta_evento = evento_seleccionado.nombre if evento_seleccionado else f'Evento #{evento_id_filtro}'
        tickets = (
            TicketQR.query
            .filter_by(evento_id=evento_id_filtro)
            .order_by(TicketQR.fecha_creacion.desc())
            .all()
        )
    elif evento_activo:
        evento_id_filtro = evento_activo.id
        evento_seleccionado = evento_activo
        etiqueta_evento = f"{evento_activo.nombre} (ACTUAL)"
        tickets = (
            TicketQR.query
            .filter_by(evento_id=evento_activo.id)
            .order_by(TicketQR.fecha_creacion.desc())
            .all()
        )
    else:
        evento_id_filtro = None
        etiqueta_evento = 'Sin evento activo'
        tickets = TicketQR.query.order_by(TicketQR.fecha_creacion.desc()).all()

    resumen_map = {}
    totales_rrpp = {
        'tickets_total': 0,
        'personas_emitidas': 0,
        'personas_ingresadas': 0,
        'pendientes': 0,
        'canjeados': 0,
        'parciales': 0,
        'vencidos': 0,
        'anulados': 0,
    }

    for t in tickets:
        vid = t.vendedor_id
        if vid not in resumen_map:
            resumen_map[vid] = {
                'vendedor_id': vid,
                'nombre': t.vendedor.nombre_completo if t.vendedor else 'Sin asignar',
                'username': t.vendedor.username if t.vendedor else '-',
                'tickets_total': 0,
                'personas_emitidas': 0,
                'personas_ingresadas': 0,
                'pendientes': 0,
                'canjeados': 0,
                'parciales': 0,
                'vencidos': 0,
                'anulados': 0,
            }

        item = resumen_map[vid]
        emitidas = t.total_entradas or 0
        ingresadas = t.entradas_usadas or 0

        item['tickets_total'] += 1
        item['personas_emitidas'] += emitidas
        item['personas_ingresadas'] += ingresadas

        totales_rrpp['tickets_total'] += 1
        totales_rrpp['personas_emitidas'] += emitidas
        totales_rrpp['personas_ingresadas'] += ingresadas

        estado = (t.estado or 'pendiente').strip().lower()
        if estado == 'pendiente':
            item['pendientes'] += 1
            totales_rrpp['pendientes'] += 1
        elif estado == 'canjeado':
            item['canjeados'] += 1
            totales_rrpp['canjeados'] += 1
        elif estado == 'parcial':
            item['parciales'] += 1
            totales_rrpp['parciales'] += 1
        elif estado == 'vencido':
            item['vencidos'] += 1
            totales_rrpp['vencidos'] += 1
        elif estado == 'anulado':
            item['anulados'] += 1
            totales_rrpp['anulados'] += 1

    resumen_rrpp = sorted(
        resumen_map.values(),
        key=lambda x: (x['personas_ingresadas'], x['tickets_total']),
        reverse=True
    )

    return {
        'eventos': eventos,
        'evento_activo': evento_activo,
        'evento_id_filtro': evento_id_filtro,
        'evento_seleccionado': evento_seleccionado,
        'etiqueta_evento': etiqueta_evento,
        'tickets': tickets,
        'resumen_rrpp': resumen_rrpp,
        'totales_rrpp': totales_rrpp,
    }


# --- HELPERS DE FIDELIZACIÓN ---
def _obtener_operador_actual_id():
    return session.get('usuario_id')


def _obtener_evento_actual_id():
    ev = Evento.query.filter_by(es_evento_actual=True, estado='activo').first()
    if not ev:
        ev = Evento.query.filter_by(es_evento_actual=True).first()
    return ev.id if ev else None


def _estado_qr_cliente(cliente, ahora=None):
    """
    Evalúa si el QR del socio está inhabilitado de forma permanente o temporal.
    Retorna (inhabilitado: bool, motivo: str, hasta_dt: datetime | None).
    """
    if not cliente:
        return True, "Socio no encontrado.", None

    ahora = ahora or ahora_argentina()
    inhabilitado_flag = bool(getattr(cliente, 'qr_inhabilitado', False))
    hasta_dt = getattr(cliente, 'inhabilitado_hasta', None)
    motivo_guardado = (getattr(cliente, 'motivo_inhabilitacion', None) or '').strip()

    if isinstance(hasta_dt, datetime) and hasta_dt.tzinfo is not None:
        hasta_dt = hasta_dt.astimezone(TZ_AR).replace(tzinfo=None)

    # Si tenía bloqueo temporal y ya venció el plazo, se reactiva automáticamente
    if isinstance(hasta_dt, datetime) and ahora >= hasta_dt:
        if hasattr(cliente, 'qr_inhabilitado'):
            cliente.qr_inhabilitado = False
        if hasattr(cliente, 'inhabilitado_hasta'):
            cliente.inhabilitado_hasta = None
        if hasattr(cliente, 'motivo_inhabilitacion'):
            cliente.motivo_inhabilitacion = None
        db.session.commit()
        return False, "", None

    if inhabilitado_flag or (isinstance(hasta_dt, datetime) and ahora < hasta_dt):
        if isinstance(hasta_dt, datetime):
            texto_plazo = f"hasta el {hasta_dt.strftime('%d/%m/%Y %H:%M')}"
        else:
            texto_plazo = "de forma indefinida"
        motivo_final = f"QR inhabilitado ({texto_plazo})"
        if motivo_guardado:
            motivo_final += f": {motivo_guardado}"
        return True, motivo_final, hasta_dt

    return False, "", None


def _registrar_historial_fidelizacion(cliente_id, codigo_escaneado, tipo_lectura, detalle, beneficio_id=None, fecha=None):
    reg = HistorialFidelizacion(
        cliente_id=cliente_id,
        beneficio_id=beneficio_id,
        evento_id=_obtener_evento_actual_id(),
        operador_id=_obtener_operador_actual_id(),
        codigo_escaneado=codigo_escaneado,
        tipo_lectura=tipo_lectura,
        detalle=detalle,
        fecha_registro=fecha or ahora_argentina()
    )
    db.session.add(reg)
    return reg


# --- DECORADOR DE ROLES ---
def login_required(roles=None):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if 'usuario_id' not in session:
                flash('Por favor inicia sesión.', 'warning')
                return redirect(url_for('login'))
            if roles and session.get('usuario_rol') not in roles:
                flash('No tienes permisos para acceder aquí.', 'danger')
                return redirect(url_for('dashboard'))
            return f(*args, **kwargs)
        return decorated_function
    return decorator


# ----------------------------- ENVÍO DE MENSAJE DE BIENVENIDA ---------------------------------

def enviar_correo_bienvenida_async(app, cliente_id):
    """Envía el correo de bienvenida en segundo plano dentro del contexto de Flask."""
    with app.app_context():
        cliente = Cliente.query.get(cliente_id)
        if not cliente:
            return

        try:
            url_tarjeta = f"https://ananaclub.online/fidelizacion/tarjeta/{cliente.dni}"
            asunto = "🍸 ¡Bienvenido a ANANA CLUB! Tu Tarjeta VIP ya está lista"

            cuerpo_html = f"""
            <div style="background-color: #08080c; color: #ffffff; padding: 30px; font-family: 'Montserrat', Arial, sans-serif; border-radius: 12px; max-width: 600px; margin: auto;">
                <div style="text-align: center; margin-bottom: 20px;">
                    <h2 style="color: #d4af37; margin: 0; font-size: 28px;">ANANA CLUB</h2>
                    <p style="font-size: 14px; color: #b0b0b0; margin-top: 5px;">Membresía VIP & Pasaporte Digital</p>
                </div>
                
                <p>Hola <strong style="color: #d4af37;">{cliente.nombre_completo}</strong>,</p>
                <p>¡Gracias por sumarte! Tu registro en <strong>ANANA CLUB</strong> se ha completado con éxito.</p>
                
                <div style="background: #12121a; border: 1px solid #d4af37; padding: 20px; border-radius: 10px; text-align: center; margin: 25px 0;">
                    <p style="margin: 0 0 5px 0; font-size: 12px; color: #d4af37; text-transform: uppercase; font-weight: bold;">Código de Socio:</p>
                    <h3 style="margin: 0; color: #ffffff; font-family: monospace; font-size: 22px;">{cliente.codigo_membresia}</h3>
                </div>
                
                <p>Accede a tu pasaporte digital para consultar tu QR de acceso, puntos acumulados y consumiciones de bienvenida:</p>
                
                <div style="text-align: center; margin: 30px 0;">
                    <a href="{url_tarjeta}" style="background: linear-gradient(45deg, #d4af37, #f9e076); color: #000000; padding: 14px 28px; text-decoration: none; font-weight: bold; border-radius: 50px; display: inline-block; text-transform: uppercase; font-size: 13px; letter-spacing: 1px;">VER MI TARJETA VIP</a>
                </div>
                
                <hr style="border: 0; border-top: 1px solid #222; margin: 30px 0;">
                <p style="font-size: 11px; color: #666666; text-align: center; margin: 0;">
                    ANANA CLUB — Sistema de Fidelización.<br>Si no solicitaste este alta, puedes ignorar este mensaje.
                </p>
            </div>
            """

            msg = Message(asunto, recipients=[cliente.email], html=cuerpo_html)
            mail.send(msg)
            print(f"[OK] Correo de bienvenida enviado a {cliente.email}")
        except Exception as e:
            print(f"[ERROR] Falló el envío de correo a {cliente.email}: {e}")


def disparar_correo_bienvenida(cliente_id):
    """Obtiene la instancia actual de la app y lanza el hilo secundario."""
    app = current_app._get_current_object()
    threading.Thread(target=enviar_correo_bienvenida_async, args=(app, cliente_id)).start()


def registrar_rutas(app):

    # ==========================================
    # 🎰 RUTAS DE LA RULETA (PRESERVADAS)
    # ==========================================
    @app.route('/ruleta')
    def index():
        evento_activo = Evento.query.filter_by(es_evento_actual=True, estado='activo').first()
        premios_db = Premio.query.filter_by(evento_id=evento_activo.id, activo=True).all() if evento_activo else []
        return render_template('index.html', premios=premios_db)

    @app.route('/girar', methods=['POST'])
    def girar():
        evento_activo = Evento.query.filter_by(es_evento_actual=True, estado='activo').first()
        if not evento_activo:
            return jsonify({"error": "No hay un evento activo."}), 400
        premios_activos = Premio.query.filter_by(evento_id=evento_activo.id, activo=True).all()
        if not premios_activos:
            return jsonify({"error": "No hay premios."}), 400
        pesos = [p.probabilidad for p in premios_activos]
        premio_ganado = random.choices(premios_activos, weights=pesos, k=1)[0]
        session['premio_provisional'] = {
            'evento_id': evento_activo.id,
            'premio': premio_ganado.titulo,
            'es_joker': premio_ganado.es_joker
        }
        return jsonify({"success": True, "premio": premio_ganado.titulo, "es_joker": premio_ganado.es_joker})

    @app.route('/guardar_ganador', methods=['POST'])
    def guardar_ganador():
        datos_json = request.get_json(force=True, silent=True) or request.form
        nombre, telefono = datos_json.get('nombre'), datos_json.get('telefono')
        premio_prov = session.get('premio_provisional')
        if not premio_prov or not nombre or not telefono:
            return jsonify({"error": "Sesión expirada."}), 400
        codigo_ticket = f"ANANA-{uuid.uuid4().hex[:8].upper()}"
        nuevo_ganador = Ganador(
            evento_id=premio_prov['evento_id'],
            nombre=nombre,
            telefono=telefono,
            premio=premio_prov['premio'],
            codigo_ticket=codigo_ticket
        )
        db.session.add(nuevo_ganador)
        db.session.commit()
        session['ultimo_ganador'] = {
            'id': nuevo_ganador.id,
            'nombre': nombre,
            'telefono': telefono,
            'premio': premio_prov['premio'],
            'codigo_ticket': codigo_ticket
        }
        session.pop('premio_provisional', None)
        return jsonify({"success": True})

    @app.route('/reclamar')
    def reclamar():
        datos = session.get('ultimo_ganador')
        if not datos:
            return redirect(url_for('index'))
        num_whatsapp = "5493876552273"
        mensaje = (
            f"¡Hola! Gané en ANANA CLUB 🎉\n"
            f"🎁 Premio: {datos['premio']}\n"
            f"👤 Nombre: {datos['nombre']}\n"
            f"🎫 Ticket: {datos['codigo_ticket']}"
        )
        link_whatsapp = f"https://wa.me/{num_whatsapp}?text={urllib.parse.quote(mensaje)}"
        return render_template('gracias.html', datos=datos, link_whatsapp=link_whatsapp)

    @app.route('/descargar_ticket/<codigo_ticket>')
    def descargar_ticket_publico(codigo_ticket):
        ganador = Ganador.query.filter_by(codigo_ticket=codigo_ticket).first_or_404()
        buffer = io.BytesIO()
        c = canvas.Canvas(buffer, pagesize=letter)
        card_x, card_y, card_w, card_h = 96, 76, 420, 640
        c.setFillColor(colors.HexColor('#12121a'))
        c.roundRect(card_x, card_y, card_w, card_h, 16, fill=1, stroke=0)
        c.setStrokeColor(colors.HexColor('#d4af37'))
        c.setLineWidth(2.5)
        c.roundRect(card_x, card_y, card_w, card_h, 16, fill=0, stroke=1)

        c.setFillColor(colors.HexColor('#d4af37'))
        c.setFont("Helvetica-Bold", 20)
        c.drawCentredString(card_x + (card_w / 2), card_y + card_h - 45, "ANANA CLUB 🍍")

        url_validacion = f"https://ananaclub.online/admin/validar/{ganador.codigo_ticket}"
        qr = qrcode.QRCode(version=1, box_size=10, border=2)
        qr.add_data(url_validacion)
        qr.make(fit=True)
        img_qr = qr.make_image(fill_color="black", back_color="white")
        img_buffer = io.BytesIO()
        img_qr.save(img_buffer, format="PNG")
        img_buffer.seek(0)
        c.drawImage(ImageReader(img_buffer), card_x + 135, card_y + 115, width=150, height=150)
        c.save()
        buffer.seek(0)
        return send_file(
            buffer,
            as_attachment=True,
            download_name=f"Ticket_{ganador.codigo_ticket}.pdf",
            mimetype='application/pdf'
        )

    # ==========================================
    # 🔐 AUTENTICACIÓN MULTINIVEL (LOGIN GENERAL)
    # ==========================================
    @app.route('/', methods=['GET', 'POST'])
    def login():
        if request.method == 'POST':
            username = request.form.get('username', '').strip()
            password = request.form.get('password', '').strip()

            usuario = Usuario.query.filter_by(username=username, activo=True).first()
            usuario_inactivo = Usuario.query.filter_by(username=username, activo=False).first()

            if usuario and usuario.check_password(password):
                session['usuario_id'] = usuario.id
                session['usuario_nombre'] = usuario.nombre_completo
                session['usuario_rol'] = usuario.rol
                return redirect(url_for('dashboard'))
            elif usuario_inactivo and usuario_inactivo.check_password(password):
                flash('🚫 Tu cuenta ha sido inhabilitada por la administración.', 'danger')
            else:
                flash('Usuario o contraseña incorrectos.', 'danger')

        return render_template('auth/login.html')

    @app.route('/logout')
    def logout():
        session.clear()
        return redirect(url_for('login'))

    @app.route('/dashboard')
    @login_required()
    def dashboard():
        rol = session.get('usuario_rol')
        if rol == 'admin':
            return redirect(url_for('admin_dashboard'))
        elif rol == 'supervisor':
            return redirect(url_for('supervisor_dashboard'))
        elif rol == 'portero':
            return redirect(url_for('vista_escaneo'))
        else:
            return redirect(url_for('rrpp_dashboard'))

    # ==========================================
    # 🎟️ PANEL RRPP / VENDEDORES (MULTIEVENTO)
    # ==========================================
    @app.route('/rrpp')
    @login_required(roles=['rrpp', 'supervisor', 'admin'])
    def rrpp_dashboard():
        usuario_id = session.get('usuario_id')
        evento_activo = Evento.query.filter_by(es_evento_actual=True, estado='activo').first()

        evento_vencido = False
        motivo_vencido = ""

        if evento_activo:
            evento_vencido, motivo_vencido = evento_esta_vencido(evento_activo)
            tickets = TicketQR.query.filter_by(
                vendedor_id=usuario_id,
                evento_id=evento_activo.id
            ).order_by(TicketQR.fecha_creacion.desc()).all()
        else:
            tickets = []
            motivo_vencido = "No hay ningún evento activo configurado."

        total_generados = len(tickets)
        total_canjeados = sum(1 for t in tickets if t.estado == 'canjeado')
        total_parciales = sum(1 for t in tickets if t.estado == 'parcial')

        return render_template(
            'rrpp/dashboard.html',
            tickets=tickets,
            evento_activo=evento_activo,
            evento_vencido=evento_vencido,
            motivo_vencido=motivo_vencido,
            total_generados=total_generados,
            total_canjeados=total_canjeados,
            total_parciales=total_parciales
        )

    @app.route('/rrpp/generar_pase', methods=['POST'])
    @login_required(roles=['rrpp', 'supervisor', 'admin'])
    def generar_pase():
        datos_json = request.get_json(force=True, silent=True) or request.form
        rol_usuario = session.get('usuario_rol')
        usuario_id = session.get('usuario_id')

        evento_id_req = datos_json.get('evento_id')
        evento_objetivo = None

        if rol_usuario in ['admin', 'supervisor'] and str(evento_id_req or '').strip().isdigit():
            evento_objetivo = Evento.query.get(int(str(evento_id_req).strip()))
            if not evento_objetivo:
                return jsonify({
                    "success": False,
                    "evento_vencido": False,
                    "error": "El evento seleccionado no existe."
                }), 404
        else:
            evento_objetivo = Evento.query.filter_by(es_evento_actual=True, estado='activo').first()
            if not evento_objetivo:
                return jsonify({
                    "success": False,
                    "evento_vencido": False,
                    "error": "No hay ningún evento activo configurado."
                }), 400

            if rol_usuario == 'rrpp' and not rrpp_habilitado_en_evento(usuario_id, evento_objetivo):
                return jsonify({
                    "success": False,
                    "evento_vencido": False,
                    "error": f"No estás habilitado para emitir QR en '{evento_objetivo.nombre}'."
                }), 403

        es_cortesia_req = datos_json.get('es_cortesia') in [True, 'true', '1', 'on']
        es_cortesia_final = es_cortesia_req if rol_usuario in ['admin', 'supervisor'] else False

        if not es_cortesia_final:
            vencido, motivo = evento_esta_vencido(evento_objetivo)
            if vencido:
                return jsonify({
                    "success": False,
                    "evento_vencido": True,
                    "error": motivo
                }), 400

        nombre = datos_json.get('nombre')
        dni = datos_json.get('dni')
        whatsapp = str(datos_json.get('whatsapp', '')).replace('+', '').replace(' ', '').replace('-', '')

        try:
            cantidad = int(datos_json.get('cantidad', 1))
        except (ValueError, TypeError):
            cantidad = 1

        if not nombre or not dni or not whatsapp or cantidad < 1:
            return jsonify({"success": False, "error": "Todos los campos son obligatorios."}), 400

        codigo_ticket = f"ANANA-PASS-{uuid.uuid4().hex[:8].upper()}"

        nuevo_ticket = TicketQR(
            codigo_qr=codigo_ticket,
            vendedor_id=usuario_id,
            evento_id=evento_objetivo.id,
            titular_nombre=nombre,
            titular_dni=dni,
            titular_whatsapp=whatsapp,
            total_entradas=cantidad,
            entradas_usadas=0,
            estado='pendiente',
            es_cortesia=es_cortesia_final
        )
        db.session.add(nuevo_ticket)
        db.session.commit()

        link_pdf = url_for('descargar_pdf_rrpp', codigo=codigo_ticket, _external=True)

        tipo_pass = "PASE DE CORTESÍA (VIP SIN LÍMITE HORARIO)" if es_cortesia_final else "Pase VIP"
        mensaje = (
            f"¡Hola {nombre}! 🎉 Aquí tienes tu {tipo_pass} para ANANA CLUB ({evento_objetivo.nombre}).\n\n"
            f"🎫 Titular: {nombre}\n"
            f"👥 Cantidad de entradas: {cantidad}\n"
            f"🆔 Código: {codigo_ticket}\n\n"
            f"Descarga tu ticket digital aquí:\n{link_pdf}"
        )
        link_wa = f"https://wa.me/{whatsapp}?text={urllib.parse.quote(mensaje)}"

        return jsonify({"success": True, "link_whatsapp": link_wa, "codigo_ticket": codigo_ticket})

    # PDF del Pase (Público para descarga desde WhatsApp)
    @app.route('/rrpp/ticket/pdf/<codigo>')
    def descargar_pdf_rrpp(codigo):
        ticket = TicketQR.query.filter_by(codigo_qr=codigo).first_or_404()

        qr_img = qrcode.make(ticket.codigo_qr)
        qr_path = f"temp_qr_{codigo}.png"
        qr_img.save(qr_path)

        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=letter,
            rightMargin=40, leftMargin=40,
            topMargin=40, bottomMargin=40
        )

        story = []
        styles = getSampleStyleSheet()

        if ticket.es_cortesia:
            color_principal = colors.HexColor('#A6A6A6')
            color_borde = colors.HexColor('#CCCCCC')
            color_fondo = colors.HexColor('#F5F5F7')
            titulo_texto = "CORTESÍA SPECIAL PASS ✨"
        else:
            color_principal = colors.HexColor('#D4AF37')
            color_borde = colors.HexColor('#E5D8B0')
            color_fondo = colors.HexColor('#FDFBF7')
            titulo_texto = "VIP PASS 🎫"

        estilo_titulo = ParagraphStyle(
            'TituloVIP', parent=styles['Normal'],
            fontName='Helvetica-Bold', fontSize=18,
            textColor=color_principal, alignment=1, spaceAfter=10
        )

        estilo_sub = ParagraphStyle(
            'SubVIP', parent=styles['Normal'],
            fontName='Helvetica', fontSize=10,
            textColor=colors.HexColor('#888888'), alignment=1, spaceAfter=15
        )

        estilo_texto = ParagraphStyle(
            'TextoVIP', parent=styles['Normal'],
            fontName='Helvetica', fontSize=12,
            textColor=colors.HexColor('#222222'), alignment=1, spaceAfter=6
        )

        estilo_codigo = ParagraphStyle(
            'CodigoVIP', parent=styles['Normal'],
            fontName='Helvetica-Bold', fontSize=14,
            textColor=color_principal, alignment=1, spaceAfter=10
        )

        logo_path = "static/images/anana_logo_transparente.png"
        try:
            story.append(Image(logo_path, width=120, height=60))
            story.append(Spacer(1, 10))
        except Exception:
            pass

        if ticket.evento and ticket.evento.imagen_flyer:
            flyer_path = os.path.join('static', 'uploads', ticket.evento.imagen_flyer)
            if os.path.exists(flyer_path):
                try:
                    img_read = ImageReader(flyer_path)
                    orig_w, orig_h = img_read.getSize()

                    max_w = 180
                    aspect_ratio = orig_h / orig_w
                    new_h = max_w * aspect_ratio

                    story.append(Image(flyer_path, width=max_w, height=new_h))
                    story.append(Spacer(1, 10))
                except Exception as e:
                    print(f"Error al cargar flyer en PDF: {e}")

        evento_nombre = ticket.evento.nombre if ticket.evento else "ANANA CLUB"
        story.append(Paragraph(f"{evento_nombre} — {titulo_texto}", estilo_titulo))
        story.append(Paragraph("PRESENTAR ESTE QR EN PUERTA", estilo_sub))
        story.append(Spacer(1, 10))

        story.append(Image(qr_path, width=160, height=160))
        story.append(Spacer(1, 15))

        data_tabla = [
            [Paragraph(f"<b>TITULAR:</b> {ticket.titular_nombre}", estilo_texto)],
            [Paragraph(f"<b>DNI:</b> {ticket.titular_dni}", estilo_texto)],
            [Paragraph(f"<b>ACCESOS EN EL PACK:</b> {ticket.total_entradas} Persona(s)", estilo_texto)],
            [Paragraph(f"<b>CÓDIGO:</b> {ticket.codigo_qr}", estilo_codigo)]
        ]

        tabla_ticket = Table(data_tabla, colWidths=[300])
        tabla_ticket.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), color_fondo),
            ('BOX', (0, 0), (-1, -1), 2, color_principal),
            ('INNERGRID', (0, 0), (-1, -1), 0.5, color_borde),
            ('TOPPADDING', (0, 0), (-1, -1), 10),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ]))

        story.append(tabla_ticket)
        story.append(Spacer(1, 20))

        f_inicio_fmt = ticket.evento.fecha_inicio.strftime('%d/%m/%Y a las %H:%M hs') if ticket.evento else "Fecha indicada"
        f_fin_fmt = ticket.evento.fecha_fin.strftime('%d/%m/%Y a las %H:%M hs') if ticket.evento else "Hora indicada"

        estilo_footer = ParagraphStyle(
            'FooterVIP', parent=styles['Normal'],
            fontName='Helvetica-Oblique', fontSize=8,
            textColor=colors.HexColor('#666666'), alignment=1
        )

        if ticket.es_cortesia:
            texto_leyenda = f"✨ **PASE DE CORTESÍA VIP**: Pase personal e intransferible. Válido para el evento ({f_inicio_fmt}). **Sin restricción de horario de ingreso**."
        else:
            texto_leyenda = f"Este pase es personal e intransferible. Válido únicamente dentro del horario del evento indicado: del {f_inicio_fmt} al {f_fin_fmt}."

        story.append(Paragraph(texto_leyenda, estilo_footer))
        doc.build(story)

        if os.path.exists(qr_path):
            os.remove(qr_path)

        buffer.seek(0)
        prefix = "CORTESIA_VIP" if ticket.es_cortesia else "ANANA_VIP"
        return send_file(
            buffer,
            as_attachment=True,
            download_name=f"{prefix}_{ticket.codigo_qr}.pdf",
            mimetype='application/pdf'
        )

    # ==========================================
    # 🚪 PANEL DE PORTERÍA Y SEGURIDAD
    # ==========================================
    @app.route('/portero')
    @login_required(roles=['portero', 'admin', 'supervisor'])
    def portero_dashboard():
        evento_activo = Evento.query.filter_by(es_evento_actual=True, estado='activo').first()

        if evento_activo:
            tickets = TicketQR.query.filter_by(evento_id=evento_activo.id).all()
        else:
            tickets = []

        pendientes = sum(1 for t in tickets if t.estado == 'pendiente')
        parciales = sum(1 for t in tickets if t.estado == 'parcial')
        canjeados = sum(1 for t in tickets if t.estado == 'canjeado')
        vencidos = sum(1 for t in tickets if t.estado == 'vencido')
        anulados = sum(1 for t in tickets if t.estado == 'anulado')
        total_pases = len(tickets)

        return render_template(
            'portero/dashboard.html',
            evento_activo=evento_activo,
            pendientes=pendientes,
            parciales=parciales,
            canjeados=canjeados,
            vencidos=vencidos,
            anulados=anulados,
            total_pases=total_pases
        )

    # ==========================================
    # 📷 ESCANEO Y VALIDACIÓN (ADMIN, SUP, PORTERO)
    # ==========================================
    @app.route('/admin/escaneo')
    @login_required(roles=['admin', 'supervisor', 'portero'])
    def vista_escaneo():
        return render_template('admin/escaneo.html')

    @app.route('/admin/validar/<codigo>', methods=['GET', 'POST'])
    @login_required(roles=['admin', 'supervisor', 'portero'])
    def validar_ticket(codigo):
        ticket = TicketQR.query.filter_by(codigo_qr=codigo).first()

        if ticket and ticket.estado != 'anulado':
            ticket.actualizar_estado()
            db.session.commit()

        if request.method == 'POST':
            if not ticket:
                flash('El ticket no existe.', 'danger')
                return redirect(url_for('vista_escaneo'))

            if ticket.estado == 'anulado':
                flash('🚫 ESTE PASE FUE ANULADO POR LA ADMINISTRACIÓN.', 'danger')
                return redirect(url_for('validar_ticket', codigo=codigo))

            if ticket.estado == 'vencido':
                flash('❌ Este pase corresponde a un evento vencido.', 'danger')
                return redirect(url_for('validar_ticket', codigo=codigo))

            disponibles = ticket.total_entradas - ticket.entradas_usadas

            try:
                ingresan = int(request.form.get('entradas_a_ingresar', 0))
            except ValueError:
                ingresan = 0

            if ingresan <= 0 or ingresan > disponibles:
                flash('Cantidad de ingresos no válida.', 'danger')
                return redirect(url_for('validar_ticket', codigo=codigo))

            ticket.entradas_usadas += ingresan
            ticket.actualizar_estado()

            db.session.commit()
            flash(f'✅ Ingreso autorizado para {ingresan} persona(s).', 'success')
            return redirect(url_for('validar_ticket', codigo=codigo))

        return render_template('admin/resultado_scan.html', ticket=ticket)

    # ==========================================
    # 📊 PANEL SUPERVISOR / ADMIN GENERAL
    # ==========================================
    @app.route('/admin/dashboard')
    @login_required(roles=['admin', 'supervisor'])
    def admin_dashboard():
        evento_param = (request.args.get('evento_id') or '').strip()
        datos = _calcular_resumen_rrpp_por_evento(evento_param)
        vendedores = Usuario.query.filter(Usuario.rol != 'admin').all()

        return render_template(
            'admin/dashboard_rrpp.html',
            tickets=datos['tickets'],
            vendedores=vendedores,
            eventos=datos['eventos'],
            evento_activo=datos['evento_activo'],
            evento_id_filtro=datos['evento_id_filtro'],
            resumen_rrpp=datos['resumen_rrpp'],
            totales_rrpp=datos['totales_rrpp']
        )

    @app.route('/admin/resumen-rrpp/pdf', methods=['GET'])
    @login_required(roles=['admin', 'supervisor'])
    def exportar_resumen_rrpp_pdf():
        evento_param = (request.args.get('evento_id') or '').strip()
        datos = _calcular_resumen_rrpp_por_evento(evento_param)
        resumen = datos['resumen_rrpp']
        totales = datos['totales_rrpp']
        etiqueta_evento = datos['etiqueta_evento']
        evento_sel = datos['evento_seleccionado']

        buffer = io.BytesIO()
        page_size = landscape(A4)
        doc = SimpleDocTemplate(
            buffer,
            pagesize=page_size,
            leftMargin=28,
            rightMargin=28,
            topMargin=26,
            bottomMargin=26
        )

        styles = getSampleStyleSheet()
        story = []

        logo_path = os.path.join('static', 'images', 'anana_logo_transparente.png')
        logo_flow = ""
        if os.path.exists(logo_path):
            try:
                logo_flow = Image(logo_path, width=75, height=38)
            except Exception:
                logo_flow = ""

        vigencia_txt = ""
        if evento_sel and evento_sel.fecha_inicio and evento_sel.fecha_fin:
            vigencia_txt = (
                f" | Vigencia: {evento_sel.fecha_inicio.strftime('%d/%m/%Y %H:%M')} hs "
                f"a {evento_sel.fecha_fin.strftime('%d/%m/%Y %H:%M')} hs"
            )

        info_text = Paragraph(
            f"<b>ANANA CLUB — RESUMEN DE PASES POR RRPP</b><br/>"
            f"<font size='9' color='#4A5568'>Filtro de Evento: <b>{etiqueta_evento}</b>{vigencia_txt} "
            f"| Emitido: {ahora_argentina().strftime('%d/%m/%Y %H:%M')} hs</font>",
            ParagraphStyle(
                'EncTexto', parent=styles['Normal'],
                fontName='Helvetica', fontSize=13,
                textColor=colors.HexColor('#11131A'), leading=16
            )
        )

        if logo_flow:
            header_table = Table([[logo_flow, info_text]], colWidths=[90, page_size[0] - 146])
            header_table.setStyle(TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('LEFTPADDING', (0, 0), (-1, -1), 4),
                ('RIGHTPADDING', (0, 0), (-1, -1), 4),
                ('TOPPADDING', (0, 0), (-1, -1), 2),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            ]))
            story.append(header_table)
        else:
            story.append(info_text)

        story.append(Spacer(1, 8))

        encabezados = [
            'RRPP / Emisor',
            'Emitidos',
            'Personas\n(Ing. / Tot.)',
            'Canjeados',
            'Parciales',
            'Pendientes',
            'Vencidos',
            'Anulados',
            'Efectividad'
        ]

        filas_tabla = [encabezados]

        for r in resumen:
            pct = (
                round((r['personas_ingresadas'] / r['personas_emitidas']) * 100)
                if r['personas_emitidas'] > 0 else 0
            )
            filas_tabla.append([
                f"{r['nombre']}\n@{r['username']}",
                str(r['tickets_total']),
                f"{r['personas_ingresadas']} / {r['personas_emitidas']}",
                str(r['canjeados']),
                str(r['parciales']),
                str(r['pendientes']),
                str(r['vencidos']),
                str(r['anulados']),
                f"{pct}%"
            ])

        if not resumen:
            filas_tabla.append([
                'No hay pases emitidos por RRPP para el evento seleccionado.',
                '-', '-', '-', '-', '-', '-', '-', '-'
            ])
        else:
            pct_total = (
                round((totales['personas_ingresadas'] / totales['personas_emitidas']) * 100)
                if totales['personas_emitidas'] > 0 else 0
            )
            filas_tabla.append([
                'TOTAL GENERAL',
                str(totales['tickets_total']),
                f"{totales['personas_ingresadas']} / {totales['personas_emitidas']}",
                str(totales['canjeados']),
                str(totales['parciales']),
                str(totales['pendientes']),
                str(totales['vencidos']),
                str(totales['anulados']),
                f"{pct_total}%"
            ])

        col_widths = [215, 65, 92, 70, 68, 72, 65, 65, 80]
        tabla = Table(filas_tabla, colWidths=col_widths, repeatRows=1)

        estilo_base = [
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#14161F')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.HexColor('#F5C84C')),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, 0), 8.5),
            ('ALIGN', (0, 0), (0, -1), 'LEFT'),
            ('ALIGN', (1, 0), (-1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
            ('FONTSIZE', (0, 1), (-1, -1), 8.5),
            ('ROWBACKGROUNDS', (0, 1), (-1, -2 if resumen else -1), [
                colors.HexColor('#FFFFFF'),
                colors.HexColor('#F6F7FA')
            ]),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
            ('LINEABOVE', (0, 0), (-1, 0), 1.2, colors.HexColor('#D4AF37')),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
            ('LEFTPADDING', (0, 0), (-1, -1), 6),
            ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ]

        if resumen:
            fila_total_idx = len(filas_tabla) - 1
            estilo_base.extend([
                ('BACKGROUND', (0, fila_total_idx), (-1, fila_total_idx), colors.HexColor('#FFFBEB')),
                ('TEXTCOLOR', (0, fila_total_idx), (-1, fila_total_idx), colors.HexColor('#11131A')),
                ('FONTNAME', (0, fila_total_idx), (-1, fila_total_idx), 'Helvetica-Bold'),
                ('FONTSIZE', (0, fila_total_idx), (-1, fila_total_idx), 9),
                ('LINEABOVE', (0, fila_total_idx), (-1, fila_total_idx), 1.5, colors.HexColor('#B4861E')),
                ('LINEBELOW', (0, fila_total_idx), (-1, fila_total_idx), 1.5, colors.HexColor('#B4861E')),
            ])
        else:
            estilo_base.append(('SPAN', (0, 1), (-1, 1)))
            estilo_base.append(('ALIGN', (0, 1), (-1, 1), 'CENTER'))

        tabla.setStyle(TableStyle(estilo_base))
        story.append(tabla)

        doc.build(story)
        buffer.seek(0)

        sufijo = evento_param if evento_param else (str(datos['evento_id_filtro']) if datos['evento_id_filtro'] else 'general')
        nombre_archivo = f"Resumen_RRPP_{sufijo}_{ahora_argentina().strftime('%Y%m%d_%H%M')}.pdf"

        return send_file(
            buffer,
            as_attachment=True,
            download_name=nombre_archivo,
            mimetype='application/pdf'
        )

    @app.route('/supervisor')
    @login_required(roles=['supervisor', 'admin'])
    def supervisor_dashboard():
        return redirect(url_for('admin_dashboard'))

    # --- GESTIÓN DE EVENTOS ---
    @app.route('/admin/eventos/crear', methods=['POST'])
    @login_required(roles=['admin'])
    def crear_evento():
        nombre = request.form.get('nombre')
        f_inicio_str = request.form.get('fecha_inicio')
        f_fin_str = request.form.get('fecha_fin')

        imagen_filename = None
        if 'imagen_flyer' in request.files:
            file = request.files['imagen_flyer']
            if file and file.filename != '':
                filename = secure_filename(file.filename)
                upload_folder = 'static/uploads'
                os.makedirs(upload_folder, exist_ok=True)

                imagen_filename = f"flyer_{uuid.uuid4().hex[:6]}_{filename}"
                file.save(os.path.join(upload_folder, imagen_filename))

        if not nombre or not f_inicio_str or not f_fin_str:
            flash('Todos los campos obligatorios del evento son requeridos.', 'danger')
            return redirect(url_for('admin_dashboard'))

        try:
            f_inicio = datetime.strptime(f_inicio_str, '%Y-%m-%dT%H:%M')
            f_fin = datetime.strptime(f_fin_str, '%Y-%m-%dT%H:%M')
        except ValueError:
            flash('Formato de fecha inválido.', 'danger')
            return redirect(url_for('admin_dashboard'))

        nuevo_evento = Evento(
            nombre=nombre,
            fecha_inicio=f_inicio,
            fecha_fin=f_fin,
            estado='activo',
            es_evento_actual=False,
            imagen_flyer=imagen_filename,
            rrpp_todos=False
        )
        db.session.add(nuevo_evento)
        db.session.commit()

        flash(f'✅ Evento "{nombre}" creado con éxito.', 'success')
        return redirect(url_for('admin_dashboard'))

    @app.route('/admin/eventos/activar/<int:evento_id>', methods=['GET', 'POST'])
    @login_required(roles=['admin'])
    def activar_evento(evento_id):
        evento = Evento.query.get_or_404(evento_id)

        if request.method == 'POST':
            modo = (request.form.get('modo_rrpp') or 'ninguno').strip()
            ids_seleccionados = []
            for raw_id in request.form.getlist('rrpp_ids'):
                if str(raw_id).isdigit():
                    ids_seleccionados.append(int(raw_id))

            Evento.query.update({Evento.es_evento_actual: False})
            evento.es_evento_actual = True
            evento.estado = 'activo'

            if modo == 'todos':
                evento.rrpp_todos = True
                evento.vendedores_asignados = []
            elif modo == 'seleccion':
                evento.rrpp_todos = False
                usuarios_rrpp = Usuario.query.filter(
                    Usuario.id.in_(ids_seleccionados),
                    Usuario.rol == 'rrpp',
                    Usuario.activo == True
                ).all() if ids_seleccionados else []
                evento.vendedores_asignados = usuarios_rrpp
            else:
                evento.rrpp_todos = False
                evento.vendedores_asignados = []

            db.session.commit()
            flash(f'⭐ Evento "{evento.nombre}" activado y habilitación de RRPP actualizada.', 'success')
            return redirect(url_for('admin_dashboard'))

        Evento.query.update({Evento.es_evento_actual: False})
        evento.es_evento_actual = True
        evento.estado = 'activo'
        db.session.commit()

        flash(f'⭐ Evento "{evento.nombre}" marcado como evento activo actual.', 'success')
        return redirect(url_for('admin_dashboard'))

    # --- GESTIÓN DE USUARIOS ---
    @app.route('/admin/usuario/agregar', methods=['POST'])
    @login_required(roles=['admin'])
    def agregar_usuario():
        nombre_completo = request.form.get('nombre_completo')
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '').strip()
        rol = request.form.get('rol', 'rrpp')

        if not nombre_completo or not username or not password:
            flash('Todos los campos son requeridos.', 'danger')
            return redirect(url_for('admin_dashboard'))

        usuario_existente = Usuario.query.filter_by(username=username).first()
        if usuario_existente:
            flash('El nombre de usuario ya existe.', 'danger')
            return redirect(url_for('admin_dashboard'))

        nuevo_usuario = Usuario(
            username=username,
            nombre_completo=nombre_completo,
            rol=rol,
            activo=True
        )
        nuevo_usuario.set_password(password)
        db.session.add(nuevo_usuario)
        db.session.commit()
        flash('✅ Usuario registrado con éxito.', 'success')
        return redirect(url_for('admin_dashboard'))

    # --- ANULACIÓN DE QR Y BLOQUEO DE VENDEDOR ---
    @app.route('/admin/vendedor/anular_pases/<int:vendedor_id>', methods=['POST'])
    @login_required(roles=['admin', 'supervisor'])
    def anular_pases_vendedor(vendedor_id):
        evento_activo = Evento.query.filter_by(es_evento_actual=True, estado='activo').first()
        if not evento_activo:
            flash('No hay ningún evento activo configurado.', 'warning')
            return redirect(url_for('admin_dashboard'))

        vendedor = Usuario.query.get_or_404(vendedor_id)
        vendedor.activo = False

        tickets = TicketQR.query.filter_by(vendedor_id=vendedor_id, evento_id=evento_activo.id).all()

        contador = 0
        for t in tickets:
            if t.estado in ['pendiente', 'parcial']:
                t.estado = 'anulado'
                contador += 1

        db.session.commit()
        flash(f'⛔ Se inhabilitó al vendedor {vendedor.nombre_completo} y se anularon sus {contador} pases activos.', 'danger')
        return redirect(url_for('admin_dashboard'))

    @app.route('/admin/usuario/toggle_activo/<int:usuario_id>')
    @login_required(roles=['admin'])
    def toggle_activo_usuario(usuario_id):
        usuario = Usuario.query.get_or_404(usuario_id)
        if usuario.id == session.get('usuario_id'):
            flash('No puedes desactivar tu propia cuenta.', 'danger')
            return redirect(url_for('admin_dashboard'))

        usuario.activo = not usuario.activo
        db.session.commit()

        estado_txt = "activado" if usuario.activo else "inhabilitado"
        flash(f'👤 El usuario {usuario.nombre_completo} ha sido {estado_txt}.', 'warning')
        return redirect(url_for('admin_dashboard'))

    @app.route('/admin/vendedor/reactivar/<int:vendedor_id>', methods=['POST'])
    @login_required(roles=['admin', 'supervisor'])
    def reactivar_vendedor(vendedor_id):
        vendedor = Usuario.query.get_or_404(vendedor_id)
        vendedor.activo = True
        db.session.commit()

        flash(f'✅ El vendedor {vendedor.nombre_completo} ha sido reactivado y ya puede ingresar a emitir pases.', 'success')
        return redirect(url_for('admin_dashboard'))

    # ==========================================
    # 💎 FIDELIZACIÓN DE CLIENTES
    # ==========================================

    @app.route('/fidelizacion/registro', methods=['GET', 'POST'])
    def registro_fidelizacion():
        if request.method == 'POST':
            nombre = request.form.get('nombre_completo', '').strip().upper()
            dni = request.form.get('dni', '').strip()
            email = request.form.get('email', '').strip().lower()
            telefono = request.form.get('telefono_whatsapp', '').strip()
            fecha_nac_str = request.form.get('fecha_nacimiento', '').strip()
            foto_base64 = request.form.get('foto_selfie_data', '')
            acepto_terms = request.form.get('acepto_terminos') == 'on'

            if not acepto_terms:
                flash('Debes aceptar los términos y condiciones para ser socio.', 'danger')
                return redirect(url_for('registro_fidelizacion'))

            if not nombre or not dni or not email or not fecha_nac_str:
                flash('Por favor completa todos los campos obligatorios.', 'danger')
                return redirect(url_for('registro_fidelizacion'))

            dni = ''.join(filter(str.isdigit, dni))

            existente = Cliente.query.filter((Cliente.dni == dni) | (Cliente.email == email)).first()
            if existente:
                flash('Ya existe un socio registrado con ese DNI o correo electrónico.', 'warning')
                return redirect(url_for('ver_tarjeta_fidelizacion', dni=existente.dni))

            try:
                fecha_nac = datetime.strptime(fecha_nac_str, '%Y-%m-%d').date()
            except ValueError:
                flash('Formato de fecha inválido.', 'danger')
                return redirect(url_for('registro_fidelizacion'))

            filename = None
            if foto_base64 and ',' in foto_base64:
                os.makedirs(UPLOAD_FOLDER_SELFIES, exist_ok=True)
                header, encoded = foto_base64.split(',', 1)
                file_data = base64.b64decode(encoded)
                filename = f"selfie_{dni}_{uuid.uuid4().hex[:8]}.jpg"
                file_path = os.path.join(UPLOAD_FOLDER_SELFIES, filename)
                with open(file_path, 'wb') as f:
                    f.write(file_data)

            codigo = f"ANANA-VIP-{uuid.uuid4().hex[:6].upper()}"

            nuevo_cliente = Cliente(
                nombre_completo=nombre,
                dni=dni,
                email=email,
                telefono_whatsapp=telefono,
                fecha_nacimiento=fecha_nac,
                foto_selfie=filename,
                codigo_membresia=codigo,
                puntos=100,
                acepto_terminos=True
            )

            regalo_bienvenida = BeneficioPasaporte(
                cliente=nuevo_cliente,
                titulo="🍸 Trago de Bienvenida VIP",
                codigo_beneficio=f"REGALO-{uuid.uuid4().hex[:6].upper()}",
                estado='disponible'
            )

            db.session.add(nuevo_cliente)
            db.session.add(regalo_bienvenida)
            db.session.commit()

            disparar_correo_bienvenida(nuevo_cliente.id)

            flash('¡Felicitaciones! Ya sos socio de ANANA CLUB.', 'success')
            return redirect(url_for('ver_tarjeta_fidelizacion', dni=dni))

        return render_template('fidelizacion/registro.html')

    @app.route('/fidelizacion/tarjeta/<dni>')
    def ver_tarjeta_fidelizacion(dni):
        cliente = Cliente.query.filter_by(dni=dni).first_or_404()
        evento_actual = Evento.query.filter_by(es_evento_actual=True).first()

        hoy = ahora_argentina().date()
        es_mes_cumple = (cliente.fecha_nacimiento.month == hoy.month)
        qr_inhabilitado, motivo_inhabilitado, hasta_dt = _estado_qr_cliente(cliente, ahora_argentina())

        return render_template(
            'fidelizacion/tarjeta.html',
            cliente=cliente,
            evento_actual=evento_actual,
            es_mes_cumple=es_mes_cumple,
            qr_inhabilitado=qr_inhabilitado,
            motivo_inhabilitado=motivo_inhabilitado,
            inhabilitado_hasta=hasta_dt
        )

    @app.route('/admin/fidelizacion')
    @login_required(roles=['admin', 'supervisor'])
    def admin_fidelizacion():
        q = (request.args.get('q') or '').strip()

        query = Cliente.query
        if q:
            fmt = f"%{q}%"
            query = query.filter(
                db.or_(
                    Cliente.nombre_completo.ilike(fmt),
                    Cliente.dni.ilike(fmt),
                    Cliente.email.ilike(fmt),
                    Cliente.codigo_membresia.ilike(fmt),
                    Cliente.telefono_whatsapp.ilike(fmt)
                )
            )

        clientes = query.order_by(Cliente.fecha_registro.desc()).all()
        ahora = ahora_argentina()

        ingresos_por_cliente = {}
        estados_qr_por_cliente = {}
        for c in clientes:
            ingresos_por_cliente[c.id] = HistorialFidelizacion.query.filter_by(
                cliente_id=c.id,
                tipo_lectura='ingreso_socio'
            ).count()

            inhabilitado, motivo, hasta_dt = _estado_qr_cliente(c, ahora)
            estados_qr_por_cliente[c.id] = {
                'inhabilitado': inhabilitado,
                'motivo': motivo,
                'hasta': hasta_dt
            }

        totales = {
            'clientes': len(clientes),
            'puntos': sum((c.puntos or 0) for c in clientes),
            'beneficios_disp': sum(
                1 for c in clientes for b in c.beneficios if b.estado == 'disponible'
            ),
            'beneficios_canj': sum(
                1 for c in clientes for b in c.beneficios if b.estado == 'canjeado'
            ),
            'qr_inhabilitados': sum(1 for v in estados_qr_por_cliente.values() if v['inhabilitado'])
        }

        return render_template(
            'admin/fidelizacion.html',
            clientes=clientes,
            totales=totales,
            ingresos_por_cliente=ingresos_por_cliente,
            estados_qr_por_cliente=estados_qr_por_cliente,
            q=q
        )

    @app.route('/admin/fidelizacion/inhabilitar/<int:cliente_id>', methods=['POST'])
    @login_required(roles=['admin', 'supervisor'])
    def inhabilitar_qr_fidelizacion(cliente_id):
        cliente = Cliente.query.get_or_404(cliente_id)
        ahora = ahora_argentina()

        tipo_bloqueo = (request.form.get('tipo_bloqueo') or 'permanente').strip().lower()
        motivo = (request.form.get('motivo') or '').strip()
        hasta_dt = None

        if tipo_bloqueo == 'temporal':
            hasta_str = (request.form.get('inhabilitado_hasta') or '').strip()
            horas_str = (request.form.get('horas_bloqueo') or '').strip()
            minutos_str = (request.form.get('minutos_bloqueo') or '').strip()

            if hasta_str:
                try:
                    hasta_dt = datetime.strptime(hasta_str, '%Y-%m-%dT%H:%M')
                except ValueError:
                    flash('Fecha y hora de finalización inválida.', 'danger')
                    return redirect(url_for('admin_fidelizacion'))
            else:
                try:
                    horas = int(horas_str) if horas_str else 0
                    minutos = int(minutos_str) if minutos_str else 0
                except ValueError:
                    flash('Horas o minutos inválidos.', 'danger')
                    return redirect(url_for('admin_fidelizacion'))

                if horas <= 0 and minutos <= 0:
                    flash('Indicá una fecha/hora de fin o una cantidad de horas/minutos mayor a 0.', 'warning')
                    return redirect(url_for('admin_fidelizacion'))

                hasta_dt = ahora + timedelta(hours=horas, minutes=minutos)

            if hasta_dt <= ahora:
                flash('La fecha/hora de finalización debe ser posterior a la hora actual.', 'warning')
                return redirect(url_for('admin_fidelizacion'))

        if hasattr(cliente, 'qr_inhabilitado'):
            cliente.qr_inhabilitado = True
        if hasattr(cliente, 'inhabilitado_hasta'):
            cliente.inhabilitado_hasta = hasta_dt
        if hasattr(cliente, 'motivo_inhabilitacion'):
            cliente.motivo_inhabilitacion = motivo or None

        detalle_hist = (
            f"QR inhabilitado hasta {hasta_dt.strftime('%d/%m/%Y %H:%M')}"
            if hasta_dt else "QR inhabilitado de forma indefinida"
        )
        if motivo:
            detalle_hist += f" ({motivo})"

        _registrar_historial_fidelizacion(
            cliente_id=cliente.id,
            codigo_escaneado=cliente.codigo_membresia,
            tipo_lectura='bloqueo_qr',
            detalle=detalle_hist,
            fecha=ahora
        )
        db.session.commit()

        flash(f'🚫 {detalle_hist} para {cliente.nombre_completo}.', 'warning')
        return redirect(url_for('admin_fidelizacion'))

    @app.route('/admin/fidelizacion/habilitar/<int:cliente_id>', methods=['POST'])
    @login_required(roles=['admin', 'supervisor'])
    def habilitar_qr_fidelizacion(cliente_id):
        cliente = Cliente.query.get_or_404(cliente_id)
        ahora = ahora_argentina()

        if hasattr(cliente, 'qr_inhabilitado'):
            cliente.qr_inhabilitado = False
        if hasattr(cliente, 'inhabilitado_hasta'):
            cliente.inhabilitado_hasta = None
        if hasattr(cliente, 'motivo_inhabilitacion'):
            cliente.motivo_inhabilitacion = None

        _registrar_historial_fidelizacion(
            cliente_id=cliente.id,
            codigo_escaneado=cliente.codigo_membresia,
            tipo_lectura='habilitacion_qr',
            detalle='QR de fidelización habilitado nuevamente',
            fecha=ahora
        )
        db.session.commit()

        flash(f'✅ QR de fidelización habilitado para {cliente.nombre_completo}.', 'success')
        return redirect(url_for('admin_fidelizacion'))

    @app.route('/admin/fidelizacion/qr/<codigo>')
    @login_required(roles=['admin', 'supervisor'])
    def descargar_qr_fidelizacion(codigo):
        codigo_limpio = (codigo or '').strip()
        if not codigo_limpio:
            abort(404)

        cliente = Cliente.query.filter(
            db.func.upper(Cliente.codigo_membresia) == codigo_limpio.upper()
        ).first()

        beneficio = None
        if not cliente:
            beneficio = BeneficioPasaporte.query.filter(
                db.func.upper(BeneficioPasaporte.codigo_beneficio) == codigo_limpio.upper()
            ).first()

        if not cliente and not beneficio:
            abort(404)

        valor_qr = cliente.codigo_membresia if cliente else beneficio.codigo_beneficio
        qr_img = qrcode.make(valor_qr)
        buffer = io.BytesIO()
        qr_img.save(buffer, format='PNG')
        buffer.seek(0)

        return send_file(
            buffer,
            mimetype='image/png',
            as_attachment=True,
            download_name=f"QR_{valor_qr}.png"
        )

    @app.route('/admin/fidelizacion/reenviar-mail/<int:cliente_id>', methods=['POST'])
    @login_required(roles=['admin', 'supervisor'])
    def reenviar_correo_fidelizacion(cliente_id):
        cliente = Cliente.query.get_or_404(cliente_id)
        disparar_correo_bienvenida(cliente.id)
        flash(f'Correo reenviado a {cliente.email} ({cliente.nombre_completo}).', 'success')
        return redirect(url_for('admin_fidelizacion'))

    @app.route('/api/fidelizacion/validar', methods=['POST'])
    @login_required(roles=['admin', 'supervisor', 'portero'])
    def api_validar_fidelizacion():
        data = request.get_json(silent=True) or request.form
        codigo = (data.get('codigo') or '').strip().upper()

        if not codigo:
            return jsonify({'ok': False, 'error': 'Código QR vacío.'}), 400

        ahora = ahora_argentina()

        beneficio = BeneficioPasaporte.query.filter(
            db.func.upper(BeneficioPasaporte.codigo_beneficio) == codigo
        ).first()

        if beneficio:
            cliente = beneficio.cliente
            inhabilitado, motivo_bloqueo, hasta_dt = _estado_qr_cliente(cliente, ahora)

            if inhabilitado:
                _registrar_historial_fidelizacion(
                    cliente_id=cliente.id,
                    codigo_escaneado=beneficio.codigo_beneficio,
                    tipo_lectura='rechazo_inhabilitado',
                    detalle=f"Intento de uso de beneficio con QR inhabilitado ({motivo_bloqueo})",
                    beneficio_id=beneficio.id,
                    fecha=ahora
                )
                db.session.commit()
                return jsonify({
                    'ok': False,
                    'inhabilitado': True,
                    'error': motivo_bloqueo,
                    'inhabilitado_hasta': hasta_dt.strftime('%d/%m/%Y %H:%M') if hasta_dt else None
                }), 403

            _registrar_historial_fidelizacion(
                cliente_id=cliente.id,
                codigo_escaneado=beneficio.codigo_beneficio,
                tipo_lectura='consulta_beneficio',
                detalle=f"Escaneo sin límite horario de beneficio: {beneficio.titulo} ({beneficio.estado})",
                beneficio_id=beneficio.id,
                fecha=ahora
            )
            db.session.commit()

            total_ingresos = HistorialFidelizacion.query.filter_by(
                cliente_id=cliente.id,
                tipo_lectura='ingreso_socio'
            ).count()

            return jsonify({
                'ok': True,
                'tipo': 'beneficio',
                'valido': beneficio.estado == 'disponible',
                'beneficio': {
                    'id': beneficio.id,
                    'titulo': beneficio.titulo,
                    'codigo_beneficio': beneficio.codigo_beneficio,
                    'estado': beneficio.estado,
                    'fecha_canje': beneficio.fecha_canje.strftime('%d/%m/%Y %H:%M') if beneficio.fecha_canje else None
                },
                'cliente': {
                    'id': cliente.id,
                    'nombre_completo': cliente.nombre_completo,
                    'dni': cliente.dni,
                    'codigo_membresia': cliente.codigo_membresia,
                    'puntos': cliente.puntos or 0,
                    'foto_selfie': cliente.foto_selfie,
                    'total_ingresos': total_ingresos,
                    'qr_inhabilitado': False
                }
            })

        cliente = Cliente.query.filter(
            db.func.upper(Cliente.codigo_membresia) == codigo
        ).first()

        if cliente:
            inhabilitado, motivo_bloqueo, hasta_dt = _estado_qr_cliente(cliente, ahora)

            if inhabilitado:
                _registrar_historial_fidelizacion(
                    cliente_id=cliente.id,
                    codigo_escaneado=cliente.codigo_membresia,
                    tipo_lectura='rechazo_inhabilitado',
                    detalle=f"Intento de ingreso con QR inhabilitado ({motivo_bloqueo})",
                    fecha=ahora
                )
                db.session.commit()
                return jsonify({
                    'ok': False,
                    'inhabilitado': True,
                    'error': motivo_bloqueo,
                    'inhabilitado_hasta': hasta_dt.strftime('%d/%m/%Y %H:%M') if hasta_dt else None
                }), 403

            _registrar_historial_fidelizacion(
                cliente_id=cliente.id,
                codigo_escaneado=cliente.codigo_membresia,
                tipo_lectura='ingreso_socio',
                detalle='Ingreso/validación de socio sin límite horario',
                fecha=ahora
            )
            db.session.commit()

            total_ingresos = HistorialFidelizacion.query.filter_by(
                cliente_id=cliente.id,
                tipo_lectura='ingreso_socio'
            ).count()

            beneficios_disp = [
                {
                    'id': b.id,
                    'titulo': b.titulo,
                    'codigo_beneficio': b.codigo_beneficio,
                    'estado': b.estado
                }
                for b in cliente.beneficios if b.estado == 'disponible'
            ]

            return jsonify({
                'ok': True,
                'tipo': 'membresia',
                'valido': True,
                'cliente': {
                    'id': cliente.id,
                    'nombre_completo': cliente.nombre_completo,
                    'dni': cliente.dni,
                    'codigo_membresia': cliente.codigo_membresia,
                    'puntos': cliente.puntos or 0,
                    'foto_selfie': cliente.foto_selfie,
                    'total_ingresos': total_ingresos,
                    'ultimo_ingreso': ahora.strftime('%d/%m/%Y %H:%M'),
                    'qr_inhabilitado': False
                },
                'beneficios_disponibles': beneficios_disp
            })

        return jsonify({'ok': False, 'error': 'Código QR no encontrado en pases ni fidelización.'}), 404

    @app.route('/api/fidelizacion/canjear-beneficio/<int:beneficio_id>', methods=['POST'])
    @login_required(roles=['admin', 'supervisor', 'portero'])
    def api_canjear_beneficio_fidelizacion(beneficio_id):
        beneficio = BeneficioPasaporte.query.get_or_404(beneficio_id)
        ahora = ahora_argentina()

        inhabilitado, motivo_bloqueo, _ = _estado_qr_cliente(beneficio.cliente, ahora)
        if inhabilitado:
            return jsonify({'ok': False, 'error': motivo_bloqueo}), 403

        if beneficio.estado == 'canjeado':
            return jsonify({'ok': False, 'error': 'Este beneficio ya fue canjeado.'}), 400

        beneficio.estado = 'canjeado'
        beneficio.fecha_canje = ahora

        _registrar_historial_fidelizacion(
            cliente_id=beneficio.cliente_id,
            codigo_escaneado=beneficio.codigo_beneficio,
            tipo_lectura='canje_beneficio',
            detalle=f"Canje confirmado sin límite horario: {beneficio.titulo}",
            beneficio_id=beneficio.id,
            fecha=ahora
        )
        db.session.commit()

        return jsonify({
            'ok': True,
            'mensaje': f"Beneficio '{beneficio.titulo}' canjeado correctamente.",
            'estado': beneficio.estado,
            'fecha_canje': beneficio.fecha_canje.strftime('%d/%m/%Y %H:%M')
        })

    @app.route('/api/fidelizacion/autorizar-ingreso', methods=['POST'])
    @login_required(roles=['admin', 'supervisor', 'portero'])
    def api_autorizar_ingreso_fidelizacion():
        data = request.get_json(silent=True) or request.form
        cliente_id = data.get('cliente_id')
        codigo = (data.get('codigo') or '').strip().upper()

        cliente = None
        if cliente_id:
            try:
                cliente = Cliente.query.get(int(cliente_id))
            except (ValueError, TypeError):
                cliente = None

        if not cliente and codigo:
            cliente = Cliente.query.filter(
                db.func.upper(Cliente.codigo_membresia) == codigo
            ).first()

        if not cliente:
            return jsonify({'ok': False, 'error': 'Socio no encontrado.'}), 404

        ahora = ahora_argentina()
        inhabilitado, motivo_bloqueo, _ = _estado_qr_cliente(cliente, ahora)
        if inhabilitado:
            return jsonify({'ok': False, 'error': motivo_bloqueo}), 403

        evento_activo = Evento.query.filter_by(es_evento_actual=True, estado='activo').first()
        if not evento_activo:
            return jsonify({
                'ok': False,
                'error': 'No hay un evento activo configurado para autorizar el ingreso.'
            }), 400

        reg = HistorialFidelizacion(
            cliente_id=cliente.id,
            beneficio_id=None,
            evento_id=evento_activo.id,
            operador_id=_obtener_operador_actual_id(),
            codigo_escaneado=codigo or cliente.codigo_membresia,
            tipo_lectura='ingreso_socio',
            detalle=f"Pase Free autorizado — Evento: {evento_activo.nombre}",
            fecha_registro=ahora
        )
        db.session.add(reg)
        db.session.commit()

        total_ingresos = HistorialFidelizacion.query.filter_by(
            cliente_id=cliente.id,
            tipo_lectura='ingreso_socio'
        ).count()

        return jsonify({
            'ok': True,
            'mensaje': f"✅ Ingreso autorizado (Pase Free) para {cliente.nombre_completo} en {evento_activo.nombre}.",
            'evento_nombre': evento_activo.nombre,
            'total_ingresos': total_ingresos,
            'hora': ahora.strftime('%d/%m/%Y %H:%M')
        })

    @app.route('/fidelizacion/cumpleanos/invitados', methods=['POST'])
    def guardar_invitados_cumple():
        cliente_id = request.form.get('cliente_id')
        evento_id = request.form.get('evento_id')
        nombres = request.form.getlist('invitado_nombre[]')
        dnis = request.form.getlist('invitado_dni[]')

        cliente = Cliente.query.get_or_404(cliente_id)

        for i in range(len(nombres)):
            nom = nombres[i].strip()
            documento = dnis[i].strip()
            if nom and documento:
                inv = InvitadoCumpleanios(
                    cumpleanero_id=cliente.id,
                    evento_id=evento_id if evento_id else None,
                    nombre_completo=nom,
                    dni=documento
                )
                db.session.add(inv)

        db.session.commit()
        flash('¡Lista de invitados cargada correctamente!', 'success')
        return redirect(url_for('ver_tarjeta_fidelizacion', dni=cliente.dni))

    # --------------------------- RUTA PARA CUMPLEAÑEROS -------------------------------------------
    @app.route('/admin/cumpleanos', methods=['GET', 'POST'])
    def admin_cumpleanos():
        if request.method == 'POST':
            config_id = request.form.get('config_id')
            config = CumpleanosConfig.query.get(config_id) if config_id else CumpleanosConfig()

            if hasattr(config, 'titulo'):
                config.titulo = request.form.get('titulo', 'Beneficio Cumpleaños')
            config.limite_amigos = int(request.form.get('limite_amigos', 5))
            config.activo = 'activo' in request.form

            evento_id_str = (request.form.get('evento_id') or '').strip()
            if evento_id_str.isdigit():
                config.evento_id = int(evento_id_str)
            elif not config.evento_id:
                ev_actual = Evento.query.filter_by(es_evento_actual=True, estado='activo').first()
                if ev_actual:
                    config.evento_id = ev_actual.id

            ini_m = int(request.form.get('ini_mes', 1))
            ini_d = int(request.form.get('ini_dia', 1))
            fin_m = int(request.form.get('fin_mes', 12))
            fin_d = int(request.form.get('fin_dia', 31))

            config.fecha_inicio_cumple = date(2024, ini_m, ini_d)
            config.fecha_fin_cumple = date(2024, fin_m, fin_d)

            vence_str = request.form.get('vence_el')
            if vence_str:
                config.vence_el = datetime.strptime(vence_str, '%Y-%m-%dT%H:%M')

            db.session.add(config)
            db.session.commit()
            flash('Configuración de cumpleaños actualizada correctamente.', 'success')
            return redirect(url_for('admin_cumpleanos'))

        eventos = Evento.query.order_by(Evento.id.desc()).all()
        evento_actual = Evento.query.filter_by(es_evento_actual=True, estado='activo').first()

        config = CumpleanosConfig.query.order_by(CumpleanosConfig.id.desc()).first()
        if not config:
            config = CumpleanosConfig(
                evento_id=evento_actual.id if evento_actual else 1,
                limite_amigos=5,
                fecha_inicio_cumple=date(2024, 1, 1),
                fecha_fin_cumple=date(2024, 12, 31),
                vence_el=ahora_argentina(),
                activo=True
            )
            if hasattr(config, 'titulo'):
                config.titulo = "Beneficio Cumpleaños ANANA"
            db.session.add(config)
            db.session.commit()

        q = request.args.get('q', '').strip()
        filtro_estado = request.args.get('estado', 'todos')
        evento_param = request.args.get('evento_id', '').strip()

        if evento_param == 'todos':
            evento_id_filtro = None
        elif evento_param.isdigit():
            evento_id_filtro = int(evento_param)
        else:
            evento_id_filtro = evento_actual.id if evento_actual else (config.evento_id if config else None)

        query = CumpleanosRegistro.query

        if evento_id_filtro is not None and hasattr(CumpleanosRegistro, 'evento_id'):
            query = query.filter(CumpleanosRegistro.evento_id == evento_id_filtro)

        if q:
            fmt = f"%{q}%"
            query = query.filter(
                db.or_(
                    CumpleanosRegistro.nombre_completo.ilike(fmt),
                    CumpleanosRegistro.dni.ilike(fmt),
                    CumpleanosRegistro.codigo_qr.ilike(fmt)
                )
            )

        registros_raw = query.order_by(CumpleanosRegistro.creado_en.desc()).all()
        ahora_ar = ahora_argentina()

        registros = []
        totales = {
            'total': 0,
            'ingresaron': 0,
            'pendientes': 0,
            'amigos_total': 0,
            'amigos_ingresaron': 0
        }

        for reg in registros_raw:
            reg_config = CumpleanosConfig.query.get(reg.config_id)
            es_valido = False
            if reg_config and reg_config.vence_el:
                vence = reg_config.vence_el
                if vence.tzinfo is not None:
                    vence = vence.astimezone(TZ_AR).replace(tzinfo=None)
                es_valido = bool(reg_config.activo) and (ahora_ar <= vence)

            amigos_count = len(reg.amigos)
            amigos_ingresados = sum(1 for a in reg.amigos if a.ingresado)

            incluir = True
            if filtro_estado == 'ingresaron' and not reg.cumpleaniero_ingreso:
                incluir = False
            elif filtro_estado == 'pendientes' and reg.cumpleaniero_ingreso:
                incluir = False
            elif filtro_estado == 'vigentes' and not es_valido:
                incluir = False

            if incluir:
                totales['total'] += 1
                totales['amigos_total'] += amigos_count
                totales['amigos_ingresaron'] += amigos_ingresados
                if reg.cumpleaniero_ingreso:
                    totales['ingresaron'] += 1
                else:
                    totales['pendientes'] += 1

                registros.append({
                    'registro': reg,
                    'config': reg_config,
                    'es_valido': es_valido,
                    'amigos_count': amigos_count,
                    'amigos_ingresados': amigos_ingresados
                })

        return render_template(
            'admin_cumpleanos.html',
            config=config,
            eventos=eventos,
            evento_actual=evento_actual,
            evento_id_filtro=evento_id_filtro,
            registros=registros,
            totales=totales,
            q=q,
            filtro_estado=filtro_estado
        )

    @app.route('/cumpleanos/<int:config_id>', methods=['GET', 'POST'])
    def registro_cumpleanos(config_id):
        config = CumpleanosConfig.query.get_or_404(config_id)
        evento = Evento.query.get(config.evento_id)
        ahora = ahora_argentina()
        vencido = ahora > config.vence_el

        if request.method == 'POST' and not vencido and config.activo:
            dni = ''.join(filter(str.isdigit, request.form.get('dni', '')))
            nombre = request.form.get('nombre_completo', '').strip().upper()
            fecha_nac_str = request.form.get('fecha_nacimiento', '')
            telefono = request.form.get('telefono', '').strip()
            email = request.form.get('email', '').strip().lower()

            existente = CumpleanosRegistro.query.filter_by(config_id=config.id, dni=dni).first()
            if existente:
                return redirect(url_for('qr_cumpleanos', codigo_qr=existente.codigo_qr))

            fecha_nac = datetime.strptime(fecha_nac_str, '%Y-%m-%d').date()
            if not cumple_en_rango(fecha_nac, config.fecha_inicio_cumple, config.fecha_fin_cumple):
                flash('Tu fecha de nacimiento no entra dentro del rango habilitado para este beneficio.', 'warning')
                return redirect(url_for('registro_cumpleanos', config_id=config.id))

            nombres_amigos = request.form.getlist('amigo_nombre[]')
            dnis_amigos = request.form.getlist('amigo_dni[]')

            registro = CumpleanosRegistro(
                config_id=config.id,
                evento_id=config.evento_id,
                dni=dni,
                nombre_completo=nombre,
                fecha_nacimiento=fecha_nac,
                telefono=telefono,
                email=email,
                codigo_qr=f"CUMP-{uuid.uuid4().hex[:10].upper()}"
            )
            db.session.add(registro)
            db.session.flush()

            cargados = 0
            for n_amigo, d_amigo in zip(nombres_amigos, dnis_amigos):
                n_clean = (n_amigo or '').strip().upper()
                d_clean = ''.join(filter(str.isdigit, d_amigo or ''))
                if n_clean and cargados < config.limite_amigos:
                    db.session.add(CumpleanosAmigo(
                        registro_id=registro.id,
                        nombre_completo=n_clean,
                        dni=d_clean or None
                    ))
                    cargados += 1

            db.session.commit()
            return redirect(url_for('qr_cumpleanos', codigo_qr=registro.codigo_qr))

        return render_template('registro_cumpleanos.html', config=config, evento=evento, vencido=vencido)

    @app.route('/cumpleanos/qr/<codigo_qr>')
    def qr_cumpleanos(codigo_qr):
        registro = CumpleanosRegistro.query.filter_by(codigo_qr=codigo_qr).first_or_404()
        config = CumpleanosConfig.query.get_or_404(registro.config_id)
        ahora = ahora_argentina()
        qr_valido = config.activo and (ahora <= config.vence_el)

        return render_template(
            'qr_cumpleanos.html',
            registro=registro,
            config=config,
            qr_valido=qr_valido,
            vence_texto=config.vence_el.strftime('%d/%m/%Y a las %H:%M hs')
        )

    @app.route('/cumpleanos/pdf/<codigo_qr>')
    def descargar_pdf_cumpleanos(codigo_qr):
        registro = CumpleanosRegistro.query.filter_by(codigo_qr=codigo_qr).first_or_404()
        config = CumpleanosConfig.query.get_or_404(registro.config_id)

        qr_img = qrcode.make(registro.codigo_qr)
        qr_path = f"temp_cump_{codigo_qr}.png"
        qr_img.save(qr_path)

        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=letter,
            rightMargin=40, leftMargin=40,
            topMargin=40, bottomMargin=40
        )

        story = []
        styles = getSampleStyleSheet()

        estilo_titulo = ParagraphStyle(
            'TituloCump', parent=styles['Normal'],
            fontName='Helvetica-Bold', fontSize=18,
            textColor=colors.HexColor('#D4AF37'), alignment=1, spaceAfter=8
        )
        estilo_sub = ParagraphStyle(
            'SubCump', parent=styles['Normal'],
            fontName='Helvetica', fontSize=10,
            textColor=colors.HexColor('#666666'), alignment=1, spaceAfter=14
        )
        estilo_texto = ParagraphStyle(
            'TextoCump', parent=styles['Normal'],
            fontName='Helvetica', fontSize=11,
            textColor=colors.HexColor('#222222'), alignment=1, spaceAfter=5
        )
        estilo_codigo = ParagraphStyle(
            'CodigoCump', parent=styles['Normal'],
            fontName='Helvetica-Bold', fontSize=14,
            textColor=colors.HexColor('#B38728'), alignment=1, spaceAfter=10
        )

        story.append(Paragraph("ANANA CLUB — PASE CUMPLEAÑOS 🎂", estilo_titulo))
        story.append(Paragraph("PRESENTÁ ESTE QR EN PUERTA JUNTO CON TU DNI", estilo_sub))
        story.append(Image(qr_path, width=155, height=155))
        story.append(Spacer(1, 14))

        data_tabla = [
            [Paragraph(f"<b>CUMPLEAÑERO:</b> {registro.nombre_completo}", estilo_texto)],
            [Paragraph(f"<b>DNI:</b> {registro.dni}", estilo_texto)],
            [Paragraph(f"<b>NACIMIENTO:</b> {registro.fecha_nacimiento.strftime('%d/%m/%Y')}", estilo_texto)],
            [Paragraph(f"<b>VENCE:</b> {config.vence_el.strftime('%d/%m/%Y %H:%M hs')}", estilo_texto)],
            [Paragraph(f"<b>CÓDIGO:</b> {registro.codigo_qr}", estilo_codigo)]
        ]

        tabla = Table(data_tabla, colWidths=[320])
        tabla.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#FDFBF7')),
            ('BOX', (0, 0), (-1, -1), 2, colors.HexColor('#D4AF37')),
            ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#E5D8B0')),
            ('TOPPADDING', (0, 0), (-1, -1), 8),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ]))
        story.append(tabla)
        story.append(Spacer(1, 14))

        if registro.amigos:
            story.append(Paragraph(f"<b>AMIGOS CARGADOS ({len(registro.amigos)}):</b>", estilo_texto))
            for idx, amigo in enumerate(registro.amigos, start=1):
                dni_txt = f" — DNI {amigo.dni}" if amigo.dni else ""
                story.append(Paragraph(f"{idx}. {amigo.nombre_completo}{dni_txt}", estilo_texto))

        doc.build(story)

        if os.path.exists(qr_path):
            os.remove(qr_path)

        buffer.seek(0)
        return send_file(
            buffer,
            as_attachment=True,
            download_name=f"CUMPLE_{registro.codigo_qr}.pdf",
            mimetype='application/pdf'
        )

    # ==========================================
    # 🎉 PASE VIP POR LISTA DE AMIGOS (/lista)
    # ==========================================
    def _obtener_evento_vigente_lista():
        evento = Evento.query.filter_by(es_evento_actual=True, estado='activo').first()
        if not evento:
            evento = Evento.query.filter_by(estado='activo').order_by(Evento.fecha_inicio.desc()).first()
        return evento

    @app.route('/lista', methods=['GET'])
    def vista_lista_amigos():
        evento_activo = _obtener_evento_vigente_lista()
        evento_vencido = False
        motivo_vencido = ""

        if not evento_activo:
            evento_vencido = True
            motivo_vencido = "No hay un evento activo configurado en este momento."
        else:
            evento_vencido, motivo_vencido = evento_esta_vencido(evento_activo)

        return render_template(
            'lista/registro_lista.html',
            evento_activo=evento_activo,
            evento_vencido=evento_vencido,
            motivo_vencido=motivo_vencido
        )

    @app.route('/api/lista/generar', methods=['POST'])
    def api_generar_lista_amigos():
        evento_activo = _obtener_evento_vigente_lista()
        if not evento_activo:
            return jsonify({'ok': False, 'error': 'No hay un evento activo disponible.'}), 400

        vencido, motivo = evento_esta_vencido(evento_activo)
        if vencido:
            return jsonify({'ok': False, 'error': motivo}), 400

        datos = request.get_json(silent=True) or request.form

        titular_nombre = (datos.get('titular_nombre') or '').strip().upper()
        titular_dni = ''.join(filter(str.isdigit, (datos.get('titular_dni') or '').strip()))
        titular_whatsapp = ''.join(filter(str.isdigit, (datos.get('titular_whatsapp') or '').strip()))
        amigos_raw = datos.get('amigos') or []

        if not titular_nombre or not titular_dni or not titular_whatsapp:
            return jsonify({
                'ok': False,
                'error': 'Completá nombre completo, DNI y WhatsApp.'
            }), 400

        if not isinstance(amigos_raw, list):
            amigos_raw = [amigos_raw]

        amigos_limpios = []
        vistos = set()
        for item in amigos_raw:
            nombre_amigo = (str(item or '')).strip().upper()
            if nombre_amigo and nombre_amigo not in vistos:
                vistos.add(nombre_amigo)
                amigos_limpios.append(nombre_amigo)

        if not amigos_limpios:
            return jsonify({
                'ok': False,
                'error': 'Ingresá al menos un amigo en la lista.'
            }), 400

        codigo_qr = f"LISTA-{uuid.uuid4().hex[:8].upper()}"
        valido_hasta = evento_activo.fecha_fin

        nuevo_pase = ListaAmigosPase(
            evento_id=evento_activo.id,
            titular_nombre=titular_nombre,
            titular_dni=titular_dni,
            titular_whatsapp=titular_whatsapp,
            codigo_qr=codigo_qr,
            valido_hasta=valido_hasta
        )
        db.session.add(nuevo_pase)
        db.session.flush()

        for nombre_amigo in amigos_limpios:
            db.session.add(ListaAmigoInvitado(
                pase_id=nuevo_pase.id,
                nombre_completo=nombre_amigo,
                ingresado=False
            ))

        db.session.commit()

        return jsonify({
            'ok': True,
            'codigo_qr': codigo_qr,
            'url_qr': url_for('ver_qr_lista_amigos', codigo_qr=codigo_qr)
        })

    @app.route('/lista/qr/<codigo_qr>', methods=['GET'])
    def ver_qr_lista_amigos(codigo_qr):
        pase = ListaAmigosPase.query.filter_by(codigo_qr=codigo_qr.strip().upper()).first_or_404()
        evento = pase.evento
        ahora = ahora_argentina()

        valido_hasta_dt = pase.valido_hasta
        if evento and evento.fecha_fin:
            valido_hasta_dt = evento.fecha_fin

        qr_vigente = bool(valido_hasta_dt and ahora <= valido_hasta_dt)
        if evento and evento.estado != 'activo':
            qr_vigente = False

        url_escaneo = url_for('portero_lista_amigos', codigo_qr=pase.codigo_qr, _external=True)
        qr_img = qrcode.make(url_escaneo)
        buf = io.BytesIO()
        qr_img.save(buf, format='PNG')
        qr_base64 = base64.b64encode(buf.getvalue()).decode('utf-8')

        total_amigos = len(pase.amigos)
        ingresados_count = sum(1 for a in pase.amigos if a.ingresado)
        faltan_ingresar = max(total_amigos - ingresados_count, 0)

        return render_template(
            'lista/qr_lista.html',
            pase=pase,
            evento=evento,
            qr_base64=qr_base64,
            qr_vigente=qr_vigente,
            valido_hasta_texto=valido_hasta_dt.strftime('%d/%m/%Y a las %H:%M hs') if valido_hasta_dt else '-',
            total_amigos=total_amigos,
            ingresados_count=ingresados_count,
            faltan_ingresar=faltan_ingresar
        )

    @app.route('/portero/lista', methods=['GET', 'POST'])
    @login_required(roles=['admin', 'supervisor', 'portero'])
    def portero_lista_amigos():
        codigo = (request.values.get('codigo_qr') or request.values.get('codigo') or '').strip().upper()
        pase = None
        evento = None
        qr_vigente = False
        valido_hasta_dt = None

        if codigo:
            pase = ListaAmigosPase.query.filter_by(codigo_qr=codigo).first()
            if not pase:
                flash('Código QR de lista de amigos no encontrado.', 'danger')
            else:
                evento = pase.evento
                ahora = ahora_argentina()
                valido_hasta_dt = evento.fecha_fin if (evento and evento.fecha_fin) else pase.valido_hasta
                qr_vigente = bool(valido_hasta_dt and ahora <= valido_hasta_dt)
                if evento and evento.estado != 'activo':
                    qr_vigente = False

        if request.method == 'POST' and request.form.get('accion') == 'autorizar_seleccion':
            pase_id = int(request.form['pase_id'])
            pase = ListaAmigosPase.query.get_or_404(pase_id)
            codigo = pase.codigo_qr
            evento = pase.evento
            ahora = ahora_argentina()
            valido_hasta_dt = evento.fecha_fin if (evento and evento.fecha_fin) else pase.valido_hasta
            qr_vigente = bool(valido_hasta_dt and ahora <= valido_hasta_dt)

            if not qr_vigente:
                flash('El beneficio de esta lista está vencido según la vigencia del evento.', 'danger')
                return redirect(url_for('portero_lista_amigos', codigo_qr=pase.codigo_qr))

            ids_tildados = {int(x) for x in request.form.getlist('amigos_ids')}
            nuevos_ingresos = 0

            for amigo in pase.amigos:
                if amigo.id in ids_tildados and not amigo.ingresado:
                    amigo.ingresado = True
                    amigo.fecha_ingreso = ahora
                    nuevos_ingresos += 1

            db.session.commit()

            faltan_ahora = sum(1 for a in pase.amigos if not a.ingresado)
            flash(
                f'✅ Ingreso actualizado ({nuevos_ingresos} nuevo(s)). Faltan pasar: {faltan_ahora} de {len(pase.amigos)}.',
                'success'
            )
            return redirect(url_for('portero_lista_amigos', codigo_qr=pase.codigo_qr))

        total_amigos = len(pase.amigos) if pase else 0
        ingresados_count = sum(1 for a in pase.amigos if a.ingresado) if pase else 0
        faltan_ingresar = max(total_amigos - ingresados_count, 0)

        return render_template(
            'lista/portero_lista.html',
            pase=pase,
            evento=evento,
            codigo=codigo,
            qr_vigente=qr_vigente,
            valido_hasta_texto=valido_hasta_dt.strftime('%d/%m/%Y a las %H:%M hs') if valido_hasta_dt else '-',
            total_amigos=total_amigos,
            ingresados_count=ingresados_count,
            faltan_ingresar=faltan_ingresar
        )

    @app.route('/portero/cumpleanos', methods=['GET', 'POST'])
    @login_required(roles=['admin', 'supervisor', 'portero'])
    def portero_cumpleanos():
        registro = None
        config = None
        qr_valido = False
        codigo = (request.values.get('codigo_qr') or '').strip().upper()

        if codigo:
            registro = CumpleanosRegistro.query.filter_by(codigo_qr=codigo).first()
            if not registro:
                flash('Código QR de cumpleaños no encontrado.', 'danger')
            else:
                config = CumpleanosConfig.query.get(registro.config_id)
                ahora = ahora_argentina()
                qr_valido = bool(config and config.activo and (ahora <= config.vence_el))

        if request.method == 'POST' and request.form.get('accion') == 'aprobar':
            reg_id = int(request.form['registro_id'])
            reg = CumpleanosRegistro.query.get_or_404(reg_id)
            cfg = CumpleanosConfig.query.get_or_404(reg.config_id)
            ahora = ahora_argentina()

            if not cfg.activo or ahora > cfg.vence_el:
                flash('Este QR de cumpleaños está vencido o inhabilitado.', 'danger')
                return redirect(url_for('vista_escaneo'))

            if request.form.get('ingresa_cumpleaniero') == '1' and not reg.cumpleaniero_ingreso:
                reg.cumpleaniero_ingreso = True
                reg.fecha_ingreso_cumpleaniero = ahora

            ids_amigos_tildados = {int(x) for x in request.form.getlist('amigos_ids')}
            for amigo in reg.amigos:
                if amigo.id in ids_amigos_tildados and not amigo.ingresado:
                    amigo.ingresado = True
                    amigo.fecha_ingreso = ahora

            db.session.commit()
            flash(f'✅ Ingreso aprobado para {reg.nombre_completo} y amigos seleccionados.', 'success')
            return redirect(url_for('vista_escaneo'))

        return render_template(
            'portero_cumpleanos.html',
            registro=registro,
            config=config,
            qr_valido=qr_valido,
            codigo=codigo
        )

    @app.route('/admin/lista-amigos', methods=['GET'])
    @login_required(roles=['admin', 'supervisor'])
    def admin_lista_amigos():
        buscar = (request.args.get('q') or '').strip().upper()
        evento_id = request.args.get('evento_id', type=int)

        query = ListaAmigosPase.query.order_by(ListaAmigosPase.fecha_creacion.desc())

        if evento_id:
            query = query.filter(ListaAmigosPase.evento_id == evento_id)

        if buscar:
            like_expr = f"%{buscar}%"
            query = query.filter(
                db.or_(
                    db.func.upper(ListaAmigosPase.codigo_qr).like(like_expr),
                    db.func.upper(ListaAmigosPase.titular_nombre).like(like_expr),
                    db.func.upper(ListaAmigosPase.titular_dni).like(like_expr),
                    db.func.upper(ListaAmigosPase.titular_whatsapp).like(like_expr)
                )
            )

        pases = query.all()
        eventos = Evento.query.order_by(Evento.fecha_inicio.desc()).all()

        filas = []
        for pase in pases:
            total = len(pase.amigos)
            ingresados = sum(1 for a in pase.amigos if a.ingresado)
            faltan = max(total - ingresados, 0)
            filas.append({
                'pase': pase,
                'total': total,
                'ingresados': ingresados,
                'faltan': faltan
            })

        return render_template(
            'lista/admin_lista_amigos.html',
            filas=filas,
            eventos=eventos,
            buscar=buscar,
            evento_id=evento_id
        )

    @app.route('/admin/lista-amigos/<int:pase_id>/reset-ingresos', methods=['POST'])
    @login_required(roles=['admin', 'supervisor'])
    def reset_ingresos_lista_amigos(pase_id):
        pase = ListaAmigosPase.query.get_or_404(pase_id)
        for amigo in pase.amigos:
            amigo.ingresado = False
            amigo.fecha_ingreso = None
        db.session.commit()
        flash(f'Ingresos de la lista {pase.codigo_qr} reseteados a 0.', 'warning')
        return redirect(url_for('admin_lista_amigos'))

    @app.route('/admin/lista-amigos/<int:pase_id>/eliminar', methods=['POST'])
    @login_required(roles=['admin', 'supervisor'])
    def eliminar_lista_amigos(pase_id):
        pase = ListaAmigosPase.query.get_or_404(pase_id)
        codigo = pase.codigo_qr
        db.session.delete(pase)
        db.session.commit()
        flash(f'Lista {codigo} eliminada correctamente.', 'success')
        return redirect(url_for('admin_lista_amigos'))