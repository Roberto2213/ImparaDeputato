import json
import os
import tempfile
import logging
import threading
from functools import wraps
from flask import Flask, render_template, jsonify, send_from_directory, request, session
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash

try:
    from build_data_cache import process_open_data, process_emiciclo, build_final_cache, _parse_simple_group
except ImportError:
    logging.warning("Modulo 'build_data_cache' non trovato.")
    def _parse_simple_group(gruppo: str) -> str:
        g_up = (gruppo or "").upper()
        if "5 STELLE" in g_up: return "Movimento 5 Stelle"
        if "FRATELLI D'ITALIA" in g_up or "FDI" in g_up: return "Fratelli d'Italia"
        if "DEMOCRATICO" in g_up or "PD" in g_up: return "Partito Democratico"
        if "LEGA" in g_up: return "Lega - Salvini Premier"
        if "FORZA ITALIA" in g_up or "FI" in g_up: return "Forza Italia"
        if "AZIONE" in g_up or "ITALIA VIVA" in g_up or "RENEW" in g_up: return "Azione - Italia Viva"
        if "VERDI" in g_up or "SINISTRA" in g_up or "AVS" in g_up: return "Alleanza Verdi e Sinistra"
        if "MODERATI" in g_up: return "Noi Moderati"
        return "Gruppo Misto"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(BASE_DIR, 'templates')
STATIC_DIR = os.path.join(BASE_DIR, 'static')

app = Flask(__name__, template_folder=TEMPLATE_DIR, static_folder=STATIC_DIR)
app.secret_key = os.environ.get('FLASK_SECRET_KEY', '9f8e7d6c5b4a3f2e1d0c9b8a7f6e5d4c3b2a1f0e9d8c7b6a5f4e3d2c1b0a9f8e')

CACHE_FILE = os.path.join(BASE_DIR, 'data_cache.json')
SEGGI_FILE = os.path.join(STATIC_DIR, 'seggi.json')

file_lock = threading.Lock()

# --- CREDENZIALI GODMODE ---
# Default Username: montecitorio_root_x19
# Default Passphrase: C4m3r4$GodMode!Transatlantico_2026#
GODMODE_USER = os.environ.get('GODMODE_USER', 'montecitorio_root_x19')
GODMODE_HASH = os.environ.get(
    'GODMODE_HASH',
    generate_password_hash('C4m3r4$GodMode!Transatlantico_2026#', method='pbkdf2:sha256:600000')
)

app.config['MAX_CONTENT_LENGTH'] = 15 * 1024 * 1024
ALLOWED_EXTENSIONS = {'json', 'html', 'svg'}


def allowed_file(filename: str) -> bool:
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def godmode_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('godmode_active'):
            return jsonify({'error': 'Accesso negato. Attiva prima la GodMode.'}), 403
        return f(*args, **kwargs)
    return decorated


def atomic_write_json(filepath: str, data) -> None:
    """Scrittura atomica su filesystem per prevenire corruzione dati in concorrenza."""
    dir_name = os.path.dirname(filepath)
    fd, tmp_path = tempfile.mkstemp(dir=dir_name, suffix='.tmp', text=True)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, filepath)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _map_group_to_seggi_code(group_name: str) -> str:
    """Converte il gruppo parlamentare nel codice colore atteso da emiciclo_moderno.html."""
    g = (group_name or '').upper()
    if "FRATELLI D'ITALIA" in g or g == "FDI": return "FDI"
    if "LEGA" in g: return "LEGA"
    if "FORZA ITALIA" in g or "FI-PPE" in g: return "FI-PPE"
    if "DEMOCRATICO" in g or "PD-IDP" in g: return "PD-IDP"
    if "5 STELLE" in g or "M5S" in g: return "M5S"
    if "VERDI" in g or "SINISTRA" in g or "AVS" in g: return "AVS"
    if "ITALIA VIVA" in g or "IVICRE" in g: return "IVICRE"
    if "AZIONE" in g or "AZ-PER" in g or "APERRE" in g: return "AZ-PER"
    if "MODERATI" in g or "NM-M-C" in g: return "NM-M-C"
    return "Misto"


@app.after_request
def add_header(response):
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate, public, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response


def get_fresh_data():
    if not os.path.exists(CACHE_FILE):
        return [], []
    with file_lock:
        try:
            with open(CACHE_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
                deputies = data.get('deputies', [])
                committees = data.get('committees', [])

                for idx, d in enumerate(deputies):
                    if not d.get('id'):
                        d['id'] = f"dep_{idx}"

                    # Normalizzazione Foto
                    foto = (d.get('photo_url') or d.get('foto') or d.get('image_url') or '').replace('http://', 'https://')
                    d['photo_url'] = foto
                    d['foto'] = foto
                    d['image_url'] = foto

                    # Normalizzazione Genere ('male' | 'female') per compatibilità frontend
                    raw_gen = str(d.get('gender') or d.get('genere') or d.get('sesso') or 'male').strip().lower()
                    norm_gen = 'female' if raw_gen in ('female', 'femmina', 'f', 'donna') else 'male'
                    d['gender'] = norm_gen
                    d['genere'] = norm_gen
                    d['sesso'] = 'Femmina' if norm_gen == 'female' else 'Maschio'

                    # Normalizzazione Collegio / Circoscrizione
                    col = d.get('constituency') or d.get('circoscrizione') or d.get('collegio') or 'N/D'
                    d['constituency'] = col
                    d['circoscrizione'] = col
                    d['collegio'] = col

                    # Normalizzazione Stato ('in_carica' | 'cessato')
                    if d.get('cessato') is True or d.get('status') == 'cessato':
                        d['status'] = 'cessato'
                        d['cessato'] = True
                    else:
                        d['status'] = 'in_carica'
                        d['cessato'] = False

                    # Normalizzazione Seggio
                    seat_val = d.get('seat') or d.get('seggio') or d.get('posto')
                    d['seat'] = str(seat_val).strip() if seat_val not in (None, '', 'None') else 'N/D'

                    # Normalizzazione Commissioni
                    comms = d.get('committees') or d.get('commissioni') or []
                    if isinstance(comms, str):
                        comms = [c.strip() for c in comms.split(',') if c.strip()]
                    d['committees'] = comms
                    d['commissioni'] = comms

                return deputies, committees
        except Exception as e:
            logging.error(f"Errore caricamento cache: {e}", exc_info=True)
            return [], []


@app.route('/')
def index():
    return render_template('training.html')


@app.route('/service-worker.js')
def service_worker():
    return send_from_directory(BASE_DIR, 'service-worker.js')


@app.route('/data_cache.json')
def serve_data_cache():
    deputies, committees = get_fresh_data()
    return jsonify({"deputies": deputies, "committees": committees})


@app.route('/api/deputies')
def get_deputies():
    deputies, _ = get_fresh_data()
    return jsonify(deputies)


@app.route('/api/groups')
def get_groups():
    deputies, _ = get_fresh_data()
    groups = set(d.get('simple_group', 'Gruppo Misto') for d in deputies if d.get('simple_group'))
    return jsonify(['Tutti'] + sorted(list(groups)))


@app.route('/api/committees')
def get_committees():
    _, committees = get_fresh_data()
    return jsonify(['Tutte'] + committees)


@app.route('/emiciclo')
def mappa_moderna():
    return render_template('emiciclo_moderno.html')


@app.route('/manifest.json')
def manifest():
    return send_from_directory(STATIC_DIR, 'manifest.json')


# ==========================================
# ENDPOINTS GODMODE (AUTENTICAZIONE & EDIT)
# ==========================================

@app.route('/api/godmode/status', methods=['GET'])
def godmode_status():
    return jsonify({'authenticated': bool(session.get('godmode_active'))})


@app.route('/api/godmode/login', methods=['POST'])
def godmode_login():
    payload = request.get_json(silent=True) or {}
    username = payload.get('username', '').strip()
    password = payload.get('password', '')

    if username == GODMODE_USER and check_password_hash(GODMODE_HASH, password):
        session.clear()
        session['godmode_active'] = True
        session.permanent = True
        return jsonify({'success': True, 'message': 'GodMode attivata con successo.'})

    return jsonify({'error': 'Credenziali GodMode non valide.'}), 403


@app.route('/api/godmode/logout', methods=['POST'])
def godmode_logout():
    session.pop('godmode_active', None)
    return jsonify({'success': True})


@app.route('/api/godmode/deputy', methods=['PUT'])
@godmode_required
def godmode_update_deputy():
    payload = request.get_json(silent=True)
    if not payload:
        return jsonify({'error': 'Payload JSON mancante.'}), 400

    lookup_key = str(payload.get('lookup_key', '')).strip()
    if not lookup_key:
        return jsonify({'error': 'Identificativo deputato (lookup_key) mancante.'}), 400

    with file_lock:
        try:
            with open(CACHE_FILE, 'r', encoding='utf-8') as f:
                cache_data = json.load(f)
        except Exception as e:
            logging.error(f"Errore lettura cache in GodMode: {e}")
            return jsonify({'error': 'Impossibile leggere data_cache.json'}), 500

        deputies = cache_data.get('deputies', [])
        all_committees = set(cache_data.get('committees', []))

        target_dep = None
        old_seat = None

        for idx, d in enumerate(deputies):
            dep_id = str(d.get('id') or f"dep_{idx}")
            dep_name = str(d.get('name') or f"{d.get('cognome', '')} {d.get('nome', '')}").strip()
            if lookup_key in (dep_id, dep_name):
                target_dep = d
                target_dep['id'] = dep_id
                old_seat = str(d.get('seat') or d.get('seggio') or '').strip()
                break

        if not target_dep:
            return jsonify({'error': 'Deputato non trovato nel database.'}), 404

        # 1. Cognome e Nome (Formato rigoroso "Cognome Nome" per la ricerca frontend)
        cognome = str(payload.get('cognome', target_dep.get('cognome', ''))).strip()
        nome = str(payload.get('nome', target_dep.get('nome', ''))).strip()
        if cognome or nome:
            target_dep['cognome'] = cognome
            target_dep['nome'] = nome
            full_name = f"{cognome} {nome}".strip()
            target_dep['name'] = full_name
            target_dep['full_name'] = full_name

        # 2. Genere ('male' | 'female')
        if 'gender' in payload or 'sesso' in payload:
            raw_g = str(payload.get('gender') or payload.get('sesso') or 'male').strip().lower()
            norm_g = 'female' if raw_g in ('female', 'femmina', 'f', 'donna') else 'male'
            target_dep['gender'] = norm_g
            target_dep['genere'] = norm_g
            target_dep['sesso'] = 'Femmina' if norm_g == 'female' else 'Maschio'

        # 3. Gruppo Parlamentare (Esteso + Semplificato per filtri)
        if 'group' in payload or 'simple_group' in payload:
            raw_group = str(payload.get('group') or payload.get('simple_group') or '').strip()
            simple_grp = str(payload.get('simple_group') or '').strip()
            if not simple_grp:
                simple_grp = _parse_simple_group(raw_group)
            if not raw_group:
                raw_group = simple_grp

            target_dep['group'] = raw_group
            target_dep['gruppo'] = raw_group
            target_dep['simple_group'] = simple_grp

        # 4. Stato Mandato ('in_carica' | 'cessato')
        if 'status' in payload or 'cessato' in payload:
            is_cessato = (
                payload.get('status') == 'cessato'
                or payload.get('cessato') is True
                or str(payload.get('cessato')).lower() == 'true'
            )
            target_dep['status'] = 'cessato' if is_cessato else 'in_carica'
            target_dep['cessato'] = is_cessato
            target_dep['is_cessato'] = is_cessato

        # 5. Seggio nell'Emiciclo (con liberazione automatica se occupato da altro deputato)
        new_seat = old_seat
        if 'seat' in payload:
            raw_seat = str(payload['seat']).strip()
            if not raw_seat or raw_seat.upper() in ('N/D', 'ND', 'NONE', 'NULL'):
                new_seat = 'N/D'
            else:
                new_seat = raw_seat

            target_dep['seat'] = new_seat
            target_dep['seggio'] = new_seat
            target_dep['posto'] = new_seat

            if new_seat != 'N/D':
                for other in deputies:
                    if other is not target_dep:
                        other_seat = str(other.get('seat') or other.get('seggio') or '').strip()
                        if other_seat == new_seat:
                            other['seat'] = 'N/D'
                            other['seggio'] = 'N/D'
                            other['posto'] = 'N/D'

        # 6. Commissioni
        if 'committees' in payload:
            raw_comms = payload['committees']
            if isinstance(raw_comms, str):
                comm_list = [c.strip() for c in raw_comms.replace(';', ',').split(',') if c.strip()]
            elif isinstance(raw_comms, list):
                comm_list = [str(c).strip() for c in raw_comms if str(c).strip()]
            else:
                comm_list = []

            target_dep['committees'] = comm_list
            target_dep['commissioni'] = comm_list
            for c in comm_list:
                all_committees.add(c)

        # 7. Circoscrizione / Collegio
        if 'constituency' in payload or 'circoscrizione' in payload:
            col = str(payload.get('constituency') or payload.get('circoscrizione') or 'N/D').strip() or 'N/D'
            target_dep['constituency'] = col
            target_dep['circoscrizione'] = col
            target_dep['collegio'] = col

        # 8. URL Foto
        if 'photo_url' in payload or 'foto' in payload:
            foto = str(payload.get('photo_url') or payload.get('foto') or '').strip().replace('http://', 'https://')
            target_dep['photo_url'] = foto
            target_dep['foto'] = foto
            target_dep['image_url'] = foto
            target_dep['image'] = foto

        cache_data['deputies'] = deputies
        cache_data['committees'] = sorted(list(all_committees))

        try:
            atomic_write_json(CACHE_FILE, cache_data)

            # Sincronizza static/seggi.json per aggiornare l'Emiciclo in tempo reale
            if os.path.exists(SEGGI_FILE):
                with open(SEGGI_FILE, 'r', encoding='utf-8') as sf:
                    seggi_data = json.load(sf)

                seggio_code = _map_group_to_seggi_code(target_dep.get('simple_group', 'Gruppo Misto'))
                is_cessato = target_dep.get('status') == 'cessato'

                for s in seggi_data:
                    s_id = str(s.get('id', '')).strip()
                    if old_seat and old_seat != 'N/D' and s_id == old_seat and old_seat != new_seat:
                        s['vacante'] = True
                        s['gruppo'] = 'vacante'
                        s['title'] = s_id
                    if new_seat and new_seat != 'N/D' and s_id == new_seat:
                        s['vacante'] = is_cessato
                        s['gruppo'] = 'vacante' if is_cessato else seggio_code
                        s['title'] = f"{s_id} - {target_dep.get('name', '').upper()} {seggio_code}"

                atomic_write_json(SEGGI_FILE, seggi_data)

            return jsonify({
                'success': True,
                'message': f"Attributi di {target_dep.get('name')} salvati con successo!",
                'deputy': target_dep,
                'committees': cache_data['committees']
            })
        except Exception as e:
            logging.error(f"Errore salvataggio GodMode: {e}", exc_info=True)
            return jsonify({'error': 'Errore durante il salvataggio su disco.'}), 500


@app.route('/api/update_cache', methods=['POST'])
@godmode_required
def update_cache():
    if 'open_data' not in request.files or 'emiciclo_data' not in request.files:
        return jsonify({'error': 'File mancanti nella richiesta.'}), 400

    open_data_file = request.files['open_data']
    emiciclo_file = request.files['emiciclo_data']

    if not open_data_file.filename or not emiciclo_file.filename:
        return jsonify({'error': 'Nessun file selezionato.'}), 400

    if not (allowed_file(open_data_file.filename) and allowed_file(emiciclo_file.filename)):
        return jsonify({'error': 'Estensione file non consentita.'}), 415

    with tempfile.TemporaryDirectory() as temp_dir:
        open_data_path = os.path.join(temp_dir, secure_filename(open_data_file.filename))
        emiciclo_path = os.path.join(temp_dir, secure_filename(emiciclo_file.filename))

        try:
            open_data_file.save(open_data_path)
            emiciclo_file.save(emiciclo_path)

            deputati_data = process_open_data(open_data_path)
            emiciclo_layout = process_emiciclo(emiciclo_path)

            with file_lock:
                build_final_cache(deputati_data, emiciclo_layout, CACHE_FILE)

            return jsonify({
                'success': True,
                'message': 'Cache rigenerata e salvata con successo sul server.'
            }), 200
        except Exception as e:
            logging.error(f"Errore generazione cache: {str(e)}", exc_info=True)
            return jsonify({'error': "Errore nell'elaborazione dei file forniti."}), 500


if __name__ == '__main__':
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port, debug=True)