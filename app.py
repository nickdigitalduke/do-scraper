from flask import Flask, render_template, request, jsonify, session, redirect, url_for, flash
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import check_password_hash, generate_password_hash
from dotenv import load_dotenv
import os
import threading
import time
import json
import glob
import requests

# Laad .env bestand (voor lokale ontwikkeling)
load_dotenv()

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'dev-secret-key-change-in-production')

# Login manager
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'
login_manager.login_message = 'Log in om toegang te krijgen tot de scraper.'

# Simpele user class
class User(UserMixin):
    def __init__(self, id):
        self.id = id

# Hardcoded login (kan later naar database)
USERS = {
    'admin': generate_password_hash(os.environ.get('ADMIN_PASSWORD', 'Migratie123!'))
}

# Beschikbare scraper-profielen
SCRAPER_PROFILES = ['Nick', 'Jeroen', 'Eduard', 'Bas', 'Rody', 'Jon', 'Agent']

# Maximaal aantal gelijktijdige scrapers
MAX_CONCURRENT_SCRAPERS = 3

@login_manager.user_loader
def load_user(user_id):
    return User(user_id)

# ─── Multi-user scraper state ────────────────────────────────────────────────
# Per-profiel sessies: { 'Nick': { status dict }, 'Jeroen': { ... }, ... }
_scraper_lock = threading.Lock()
_scraper_sessions = {}
_scraper_threads = {}


def _new_session_status():
    """Maak een lege scraper-status dict aan."""
    return {
        'running': False,
        'stop_requested': False,
        'output': [],
        'companies_count': 0,
        'error': None,
        'csv_file': None,
        'excel_file': None,
        'scraper_instance': None,
        'started_by': None,
        'started_at': None,
        'url': None,
    }


def _get_session(profile):
    """Haal sessie op voor profiel, maak aan als die niet bestaat."""
    if profile not in _scraper_sessions:
        _scraper_sessions[profile] = _new_session_status()
    return _scraper_sessions[profile]


def _active_scrapers():
    """Geeft lijst van profielen die actief aan het scrapen zijn."""
    active = []
    for profile, sess in _scraper_sessions.items():
        if sess.get('running'):
            active.append(profile)
    return active


def _get_current_profile():
    """Haal huidig geselecteerd profiel op uit Flask session."""
    return session.get('scraper_profile')


# ─── Auth routes ─────────────────────────────────────────────────────────────

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')

        if username in USERS and check_password_hash(USERS[username], password):
            user = User(username)
            login_user(user)
            return redirect(url_for('select_user'))
        else:
            flash('Ongeldige gebruikersnaam of wachtwoord', 'error')

    return render_template('login.html')


@app.route('/logout')
@login_required
def logout():
    session.pop('scraper_profile', None)
    logout_user()
    return redirect(url_for('login'))


# ─── Profiel selectie ────────────────────────────────────────────────────────

@app.route('/select-user', methods=['GET', 'POST'])
@login_required
def select_user():
    if request.method == 'POST':
        profile = request.form.get('profile')
        if profile in SCRAPER_PROFILES:
            session['scraper_profile'] = profile
            return redirect(url_for('index'))
        else:
            flash('Ongeldig profiel geselecteerd', 'error')

    active = _active_scrapers()
    return render_template('select_user.html', profiles=SCRAPER_PROFILES, active=active)


# ─── n8n integratie ──────────────────────────────────────────────────────────

def send_to_n8n(excel_path):
    """Stuur Excel naar n8n webhook voor verrijking met Ad Hoc Data."""
    webhook_url = os.environ.get('N8N_WEBHOOK_URL')
    if not webhook_url:
        print("⚠️ N8N_WEBHOOK_URL niet ingesteld - verrijking overgeslagen")
        return None

    abs_path = os.path.abspath(excel_path)
    if not os.path.exists(abs_path):
        print(f"⚠️ Excel bestand niet gevonden: {abs_path}")
        return None

    print(f"📤 Excel versturen naar n8n voor verrijking...")
    try:
        with open(abs_path, 'rb') as f:
            response = requests.post(
                webhook_url,
                files={'data': ('trustoo_scrape.xlsx', f, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')},
                timeout=300
            )

        if response.status_code == 200:
            enriched_path = abs_path.replace('.xlsx', '_verrijkt.xlsx')
            with open(enriched_path, 'wb') as f:
                f.write(response.content)
            file_size = os.path.getsize(enriched_path)
            print(f"✅ Verrijkte Excel ontvangen: {enriched_path} ({file_size} bytes)")
            return enriched_path
        else:
            print(f"⚠️ n8n gaf status {response.status_code}: {response.text[:200]}")
            return None
    except requests.exceptions.Timeout:
        print("⚠️ n8n webhook timeout (>5 min) - verrijking mislukt")
        return None
    except Exception as e:
        print(f"⚠️ Fout bij versturen naar n8n: {e}")
        return None


# ─── Output capture per profiel ──────────────────────────────────────────────

class ThreadAwareOutputCapture:
    """Vangt output van scraper-threads en routeert naar het juiste profiel."""
    def __init__(self, original_stdout, thread_id, profile):
        self._original = original_stdout
        self._scraper_thread_id = thread_id
        self._profile = profile

    def write(self, text):
        if threading.current_thread().ident == self._scraper_thread_id:
            sess = _get_session(self._profile)
            sess['output'].append(text)
            if len(sess['output']) > 1000:
                sess['output'] = sess['output'][-500:]
        self._original.write(text)

    def flush(self):
        self._original.flush()

    def __getattr__(self, name):
        return getattr(self._original, name)


# ─── Scraper thread ──────────────────────────────────────────────────────────

def run_scraper_thread(profile, url, load_existing=False):
    """Voer Trustoo scraper uit in aparte thread voor een specifiek profiel."""
    import sys

    sess = _get_session(profile)
    old_stdout = sys.stdout
    sys.stdout = ThreadAwareOutputCapture(old_stdout, threading.current_thread().ident, profile)

    try:
        def should_stop():
            return sess.get('stop_requested', False)

        from script import TrustooPreciseScraper

        scraper_instance = TrustooPreciseScraper(
            headless=True,
            load_existing=load_existing,
            stop_callback=should_stop
        )
        sess['scraper_instance'] = scraper_instance

        try:
            resume_from_checkpoint = load_existing
            companies = scraper_instance.scrape_category_page(
                url, max_additional_pages=None, resume_from_checkpoint=resume_from_checkpoint
            )

            was_stopped = scraper_instance._was_stopped or should_stop()

            if was_stopped:
                print(f"\n⚠️ Scrapen gestopt door {profile}")
            else:
                print(f"\n✅ Scrapen voltooid voor {profile}")

            print(f"📊 Totaal verzameld: {len(companies)} bedrijven")

            # Per-profiel output directory
            output_dir = os.path.join("scrapes", profile.lower())
            os.makedirs(output_dir, exist_ok=True)
            csv_path = os.path.join(output_dir, "trustoo_scrape.csv")
            excel_path = os.path.join(output_dir, "trustoo_scrape.xlsx")

            scraper_instance.save_to_csv(os.path.abspath(csv_path), silent=True)
            scraper_instance.save_to_excel(os.path.abspath(excel_path), silent=True)

            sess['companies_count'] = len(companies)
            sess['csv_file'] = csv_path
            sess['excel_file'] = excel_path

        finally:
            scraper_instance.close()
            sess['scraper_instance'] = None

    except Exception as e:
        is_stop = "STOP_REQUESTED" in str(e) or sess.get('stop_requested', False)
        if is_stop:
            sess['output'].append(f"\n\n⚠️ Scrapen gestopt door {profile}\n")
        else:
            sess['error'] = str(e)
            sess['output'].append(f"\n\n❌ Fout opgetreden: {str(e)}\n")

    finally:
        sys.stdout = old_stdout

        # Probeer bestanden te vinden als we er nog geen hebben
        try:
            output_dir = os.path.join("scrapes", profile.lower())
            if not sess.get('csv_file'):
                csv_files = glob.glob(os.path.join(output_dir, "*.csv"))
                if csv_files:
                    csv_files.sort(key=os.path.getmtime, reverse=True)
                    sess['csv_file'] = csv_files[0]
            if not sess.get('excel_file'):
                excel_files = glob.glob(os.path.join(output_dir, "*.xlsx"))
                if excel_files:
                    excel_files.sort(key=os.path.getmtime, reverse=True)
                    sess['excel_file'] = excel_files[0]
        except Exception:
            pass

        # n8n verrijking
        excel_to_enrich = sess.get('excel_file')
        if excel_to_enrich and sess.get('companies_count', 0) > 0:
            try:
                enriched_path = send_to_n8n(excel_to_enrich)
                if enriched_path:
                    sess['excel_file'] = os.path.relpath(enriched_path)
            except Exception:
                pass

        # Reset state
        with _scraper_lock:
            sess['running'] = False
            sess['stop_requested'] = False


# ─── Hoofd-pagina ────────────────────────────────────────────────────────────

@app.route('/')
@login_required
def index():
    profile = _get_current_profile()
    if not profile:
        return redirect(url_for('select_user'))
    return render_template('index.html', profile=profile)


# ─── API endpoints ───────────────────────────────────────────────────────────

@app.route('/api/start', methods=['POST'])
@login_required
def start_scraper():
    profile = _get_current_profile()
    if not profile:
        return jsonify({'error': 'Geen profiel geselecteerd'}), 400

    data = request.json
    url = data.get('url', '')

    if not url or not url.startswith('http'):
        return jsonify({'error': 'Ongeldige URL'}), 400

    with _scraper_lock:
        sess = _get_session(profile)

        # Check of dit profiel al draait
        if sess.get('running'):
            return jsonify({'error': f'Je scraper draait al (gestart om {sess.get("started_at", "?")}). Stop eerst de huidige scrape.'}), 409

        # Check max gelijktijdige scrapers
        active = _active_scrapers()
        if len(active) >= MAX_CONCURRENT_SCRAPERS:
            namen = ', '.join(active)
            return jsonify({
                'error': f'Maximum van {MAX_CONCURRENT_SCRAPERS} gelijktijdige scrapers bereikt. Actief: {namen}. Wacht tot iemand klaar is.'
            }), 409

        # Initialiseer state BINNEN de lock
        sess['running'] = True
        sess['stop_requested'] = False
        sess['output'] = [f'Scraper wordt gestart voor {profile}...\n']
        sess['companies_count'] = 0
        sess['error'] = None
        sess['csv_file'] = None
        sess['excel_file'] = None
        sess['scraper_instance'] = None
        sess['started_by'] = profile
        sess['started_at'] = time.strftime('%H:%M:%S')
        sess['url'] = url

    # Start thread NADAT lock is vrijgegeven
    thread = threading.Thread(
        target=run_scraper_thread,
        args=(profile, url, False),
        daemon=True
    )
    _scraper_threads[profile] = thread
    thread.start()

    return jsonify({'status': 'started', 'profile': profile})


@app.route('/api/stop', methods=['POST'])
@login_required
def stop_scraper():
    profile = _get_current_profile()
    if not profile:
        return jsonify({'error': 'Geen profiel geselecteerd'}), 400

    with _scraper_lock:
        sess = _get_session(profile)
        if not sess.get('running'):
            return jsonify({'error': 'Scraper draait niet'}), 400
        sess['stop_requested'] = True
        scraper_instance = sess.get('scraper_instance')

    sess['output'].append(f"\n🛑 STOP AANGEVRAAGD door {profile} - Scraper stopt...\n")

    if scraper_instance:
        try:
            scraper_instance._was_stopped = True

            if hasattr(scraper_instance, 'companies_data') and len(scraper_instance.companies_data) > 0:
                try:
                    output_dir = os.path.join("scrapes", profile.lower())
                    os.makedirs(output_dir, exist_ok=True)
                    csv_path = os.path.join(output_dir, "trustoo_scrape.csv")
                    excel_path = os.path.join(output_dir, "trustoo_scrape.xlsx")

                    scraper_instance.save_to_csv(os.path.abspath(csv_path), silent=True)
                    scraper_instance.save_to_excel(os.path.abspath(excel_path), silent=True)

                    sess['csv_file'] = csv_path
                    sess['excel_file'] = excel_path
                    sess['companies_count'] = len(scraper_instance.companies_data)
                except Exception:
                    pass
        except Exception:
            pass

    return jsonify({
        'status': 'stop_requested',
        'csv_file': sess.get('csv_file'),
        'excel_file': sess.get('excel_file'),
        'companies_count': sess.get('companies_count', 0)
    })


@app.route('/api/status', methods=['GET'])
@login_required
def get_status():
    profile = _get_current_profile()
    if not profile:
        return jsonify({'error': 'Geen profiel geselecteerd'}), 400

    sess = _get_session(profile)

    # Crash recovery: als running=True maar thread is dood, reset state
    thread = _scraper_threads.get(profile)
    if sess.get('running') and thread is not None:
        if not thread.is_alive():
            with _scraper_lock:
                if sess.get('running'):
                    sess['running'] = False
                    sess['stop_requested'] = False
                    sess['scraper_instance'] = None
                    if not sess.get('error'):
                        sess['error'] = 'Scraper is onverwacht gestopt (automatisch hersteld)'
                    sess['output'].append(
                        '\n\n--- Scraper is onverwacht gestopt. Je kunt opnieuw starten. ---\n'
                    )

    # Verzamel info over andere actieve scrapers
    others = []
    for p in _active_scrapers():
        if p != profile:
            other_sess = _scraper_sessions.get(p, {})
            others.append({
                'profile': p,
                'started_at': other_sess.get('started_at'),
                'companies_count': other_sess.get('companies_count', 0),
            })

    return jsonify({
        'running': sess.get('running', False),
        'output': ''.join(sess.get('output', [])[-500:]),
        'companies_count': sess.get('companies_count', 0),
        'error': sess.get('error'),
        'csv_file': sess.get('csv_file'),
        'excel_file': sess.get('excel_file'),
        'started_by': sess.get('started_by'),
        'started_at': sess.get('started_at'),
        'profile': profile,
        'others_running': others,
        'active_count': len(_active_scrapers()),
        'max_concurrent': MAX_CONCURRENT_SCRAPERS,
    })


@app.route('/api/reset', methods=['POST'])
@login_required
def reset_scraper():
    """Handmatige reset als de scraper vastzit."""
    profile = _get_current_profile()
    if not profile:
        return jsonify({'error': 'Geen profiel geselecteerd'}), 400

    with _scraper_lock:
        sess = _get_session(profile)
        if sess.get('running'):
            thread = _scraper_threads.get(profile)
            if thread is not None and thread.is_alive():
                return jsonify({'error': 'Scraper draait nog. Gebruik de stop knop.'}), 400
            sess['running'] = False
            sess['stop_requested'] = False
            sess['scraper_instance'] = None
            sess['error'] = None
            return jsonify({'status': 'reset', 'message': 'Scraper state hersteld'})
        return jsonify({'status': 'ok', 'message': 'Scraper was niet actief'})


@app.route('/api/download/<path:filename>')
@login_required
def download_file(filename):
    """Download een bestand."""
    from flask import send_file

    # Beveiliging: alleen bestanden uit scrapes map
    if not filename.startswith('scrapes/'):
        return jsonify({'error': 'Ongeldig pad'}), 400

    file_path = os.path.join(os.getcwd(), filename)

    if not os.path.exists(file_path):
        return jsonify({'error': 'Bestand niet gevonden'}), 404

    return send_file(file_path, as_attachment=True)


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5001))
    app.run(host='0.0.0.0', port=port, debug=False)
