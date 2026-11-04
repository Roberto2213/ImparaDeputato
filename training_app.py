import json
import os
import tempfile
import logging
import threading
from functools import wraps
from flask import Flask, render_template, jsonify, send_from_directory, request, session
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash

# Importa i moduli custom per il parsing
try:
    from build_data_cache import process_open_data, process_emiciclo, build_final_cache
except ImportError:
    logging.warning("Modulo 'build_data_cache' non trovato. Assicurati che sia presente per far funzionare l'upload.")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(BASE_DIR, 'templates')
STATIC_DIR = os.path.join(BASE_DIR, 'static')

app = Flask(__name__, template_folder=TEMPLATE_DIR, static_folder=STATIC_DIR)

# Secret key per firmare i cookie di sessione (sovrascrivibile da Render ENV)
app.secret_key = os.environ.get('FLASK_SECRET_KEY', '9f8e7d6c5b4a3f2e1d0c9b8a7f6e5d4c3b2a1f0e9d8c7b6a5f4e3d2c1b0a9f8e')

CACHE_FILE = os.path.join(BASE_DIR, 'data_cache.json')
SEGGI_FILE = os.path.join(STATIC_DIR, 'seggi.json')

# Lock globale per evitare corruzione dei JSON in caso di scritture simultanee
file_lock = threading.Lock()

# --- CREDENZIALI GODMODE ---
# Username: montecitorio_root_x19
# Passphrase: C4m3r4$GodMode!Transatlantico_2026#
GODMODE_USER = os.environ.get('GODMODE_USER', 'montecitorio_root_x19')
GODMODE_HASH = os.environ.get(
    'GODMODE_HASH',
    generate_password_hash('C4m3r4$GodMode!Transatlantico_2026#', method='pbkdf2:sha256:600000')
)

# Configurazione Sicurezza Upload
app.config['MAX_CONTENT_LENGTH'] = 15 * 1024 * 1024  # Max 15MB
ALLOWED_EXTENSIONS = {'json', 'html', 'svg'}


def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def godmode_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('godmode_active'):
            return jsonify({'error': 'Accesso negato. GodMode richiesta.'}), 403
        return f(*args, **kwargs)
    return decorated


def atomic_write_json(filepath, data):
    """Scrive un file JSON in modo atomico per prevenire file troncati o corrotti."""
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
                    # Assicura sempre un ID univoco per ogni deputato per la GodMode
                    if not d.get('id') and not d.get('persona'):
                        d['id'] = f"dep_{idx}"

                    foto = d.get('foto') or d.get('image_url') or d.get('image') or ''
                    foto = foto.replace('http://', 'https://')
                    d['foto'] = foto
                    d['image'] = foto
                    d['image_url'] = foto
                    d['img'] = foto

                    gen = d.get('genere') or d.get('gender') or d.get('sesso') or 'Maschio'
                    d['genere'] = gen
                    d['gender'] = gen
                    d['sesso'] = gen

                    col = d.get('circoscrizione') or d.get('collegio') or 'Territorio nazionale'
                    d['circoscrizione'] = col
                    d['collegio'] = col

                return deputies, committees
        except Exception as e:
            logging.error(f"Errore caricamento cache: {e}")
            return [], []


@app.route('/')
def index():
    return render_template('training.html')


@app.route('/data_cache.json')
def serve_data_cache():
    deputies, committees = get_fresh_data()
    return jsonify({
        "deputies": deputies,
        "committees": committees
    })


@app.route('/api/deputies')
def get_deputies():
    deputies, _ = get_fresh_data()
    return jsonify(deputies)


@app.route('/api/groups')
def get_groups():
    deputies, _ = get_fresh_data()
    groups = set(d.get('simple_group', 'Misto') for d in deputies if d.get('simple_group'))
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
        return jsonify({'error': 'Dati mancanti.'}), 400

    lookup_key = payload.get('lookup_key')
    if not lookup_key:
        return jsonify({'error': 'Identificativo deputato mancante.'}), 400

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
            dep_key = str(d.get('id') or d.get('persona') or f"{d.get('cognome', '')}_{d.get('nome', '')}")
            if dep_key == str(lookup_key):
                target_dep = d
                old_seat = str(d.get('seat') or d.get('seggio') or d.get('posto') or '').strip()
                break

        if not target_dep:
            return jsonify({'error': 'Deputato non trovato nel database.'}), 404

        # 1. Nome e Cognome
        if 'cognome' in payload:
            target_dep['cognome'] = str(payload['cognome']).strip()
            target_dep['lastname'] = target_dep['cognome']
        if 'nome' in payload:
            target_dep['nome'] = str(payload['nome']).strip()
            target_dep['firstname'] = target_dep['nome']
        if 'cognome' in payload or 'nome' in payload:
            target_dep['full_name'] = f"{target_dep.get('nome', '')} {target_dep.get('cognome', '')}".strip()
            target_dep['name'] = target_dep['full_name']

        # 2. Sesso / Genere (Mantiene tutti gli alias sincronizzati)
        if 'sesso' in payload:
            gen = str(payload['sesso']).strip()
            target_dep['genere'] = gen
            target_dep['gender'] = gen
            target_dep['sesso'] = gen

        # 3. Gruppo Parlamentare
        if 'simple_group' in payload:
            grp = str(payload['simple_group']).strip()
            target_dep['simple_group'] = grp
            target_dep['gruppo'] = grp
            target_dep['group'] = grp
            target_dep['nomeGruppo'] = grp

        # 4. Posto / Seggio nell'Emiciclo
        new_seat = old_seat
        if 'seat' in payload:
            raw_seat = str(payload['seat']).strip()
            new_seat = raw_seat
            # Se numerico, salva anche come intero o stringa coerente col resto della cache
            seat_val = int(raw_seat) if raw_seat.isdigit() else (raw_seat if raw_seat else None)
            target_dep['seat'] = seat_val
            target_dep['seggio'] = seat_val
            target_dep['posto'] = seat_val

            # Se il nuovo seggio apparteneva a un altro deputato, lo scollega o scambia
            if seat_val is not None:
                for other in deputies:
                    if other is not target_dep:
                        other_seat = str(other.get('seat') or other.get('seggio') or other.get('posto') or '').strip()
                        if other_seat == raw_seat:
                            other['seat'] = None
                            other['seggio'] = None
                            other['posto'] = None

        # 5. Commissioni (Accetta lista o stringa separata da virgola/punto e virgola)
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
            target_dep['commissione'] = ', '.join(comm_list) if comm_list else ''
            for c in comm_list:
                all_committees.add(c)

        # 6. Circoscrizione / Collegio, Foto e Stato Cessato
        if 'circoscrizione' in payload:
            col = str(payload['circoscrizione']).strip()
            target_dep['circoscrizione'] = col
            target_dep['collegio'] = col

        if 'foto' in payload:
            foto = str(payload['foto']).strip().replace('http://', 'https://')
            target_dep['foto'] = foto
            target_dep['image'] = foto
            target_dep['image_url'] = foto
            target_dep['img'] = foto

        if 'cessato' in payload:
            is_cessato = bool(payload['cessato'])
            target_dep['cessato'] = is_cessato
            target_dep['is_cessato'] = is_cessato

        cache_data['deputies'] = deputies
        cache_data['committees'] = sorted(list(all_committees))

        try:
            atomic_write_json(CACHE_FILE, cache_data)

            # Sincronizza anche static/seggi.json se esiste (così la mappa aggiorna subito colori e seggi!)
            if os.path.exists(SEGGI_FILE):
                with open(SEGGI_FILE, 'r', encoding='utf-8') as sf:
                    seggi_data = json.load(sf)

                for s in seggi_data:
                    s_id = str(s.get('id', '')).strip()
                    if old_seat and s_id == old_seat and old_seat != new_seat:
                        s['vacante'] = True
                        s['gruppo'] = 'vacante'
                    if new_seat and s_id == new_seat:
                        is_cessato = bool(target_dep.get('cessato'))
                        s['vacante'] = is_cessato
                        s['gruppo'] = 'vacante' if is_cessato else target_dep.get('simple_group', 'Misto')

                atomic_write_json(SEGGI_FILE, seggi_data)

            return jsonify({
                'success': True,
                'message': f"Dati di {target_dep.get('cognome')} {target_dep.get('nome')} aggiornati!",
                'deputy': target_dep
            })
        except Exception as e:
            logging.error(f"Errore salvataggio GodMode: {e}", exc_info=True)
            return jsonify({'error': 'Errore durante il salvataggio su disco.'}), 500


# --- ENDPOINT: RICEZIONE E AGGIORNAMENTO CACHE (PROTETTO DA GODMODE) ---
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
            return jsonify({'error': 'Errore nell\'elaborazione dei file forniti.'}), 500


if __name__ == '__main__':
    port = int(os.environ.get("PORT", 5000))
    logging.info(f"Server Flask avviato su http://127.0.0.1:{port}")
    app.run(host='0.0.0.0', port=port, debug=True)