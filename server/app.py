#!/usr/bin/env python3
"""ASEAN MAP local server: serves ../site and a JSON API over MariaDB.

Run from the project root with: python server/app.py
Then open: http://localhost:5000
"""
import os
import re
import time
from pathlib import Path
from flask import Flask, Response, abort, jsonify, redirect, request
from flask_cors import CORS

import pymysql
from pymysql.cursors import DictCursor
from werkzeug.middleware.proxy_fix import ProxyFix

ROOT = Path(__file__).resolve().parent.parent
env_file = ROOT / '.env'
if env_file.exists():
    for line in env_file.read_text(encoding='utf-8').splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            key, value = line.split('=', 1)
            os.environ.setdefault(key.strip(), value.strip())

PROGRAMME_LAUNCHED = int(os.getenv('PROGRAMME_LAUNCHED', 2026))

SITE = ROOT / 'site'
app = Flask(__name__, static_folder=str(SITE), static_url_path='')

# Render (and most hosts) put a proxy in front of the app. This makes Flask see the real
# scheme (https) and client IP instead of the proxy's.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# Extra allowed origins can be added without editing code:
#   CORS_ORIGINS=https://www.example.com,https://example.org
# Same-origin requests (the site calling its own /api) never need CORS.
CORS(
    app,
    resources={
        r"/api/*": {
            "origins": [
                "https://phossus.github.io",
                "http://localhost:5000",  # for local testing
                *[o.strip() for o in os.getenv('CORS_ORIGINS', '').split(',') if o.strip()],
            ]
        }
    },
)
PILLAR_FIELDS = {
    'UN_REG': 'un_regulations',
    'COP': 'conformity_of_production',
    'SAFETY_TECH': 'safety_technology',
    'SUPPORT': 'support_programme',
}

# ORDER BY fragments are selected only from this fixed allow-list.
RATING_SORTS = {
    'created_desc': 'created_at DESC, id DESC',
    'brand_asc': 'brand ASC, model ASC, id DESC',
    'stars_desc': 'stars DESC, created_at DESC, id DESC',
    'year_desc': 'model_year DESC, created_at DESC, id DESC',
}


def query(sql, args=()):
    options = {
        'host': os.getenv('DB_HOST', 'localhost'),
        'port': int(os.getenv('DB_PORT', 3306)),
        'user': os.getenv('DB_USER', 'asean_map'),
        'password': os.getenv('DB_PASSWORD', ''),
        'database': os.getenv('DB_NAME', 'asean_map'),
        'charset': 'utf8mb4',
        'cursorclass': DictCursor,
        'connect_timeout': 10,
        'read_timeout': 20,
        'write_timeout': 20,
    }

    if os.getenv('DB_SSL', 'false').lower() in ('true', '1', 'yes'):
        options['ssl'] = {'ssl': {}}  # non-empty dict = TLS on

    last_err = None
    for attempt in range(3):
        conn = None
        try:
            conn = pymysql.connect(**options)
            with conn.cursor() as cur:
                cur.execute(sql, args)
                return cur.fetchall()
        except pymysql.err.OperationalError as err:
            if err.args and err.args[0] in (1045, 1049):  # wrong password / database name: retrying won't help
                raise
            last_err = err
            app.logger.warning('DB attempt %d failed: %s', attempt + 1, err)
            time.sleep(4)
        finally:
            if conn is not None:
                conn.close()
    raise last_err

def num(value):
    return float(value) if value is not None else None


def iso_value(value):
    """Convert Python date/datetime values to stable ISO strings for JavaScript."""
    return value.isoformat() if value is not None and hasattr(value, 'isoformat') else value


def image_url(row):
    """Photo endpoint URL; updated_at changes the browser cache key after an image edit."""
    if not row.get('has_image'):
        return None
    updated = row.get('updated_at')
    version = int(updated.timestamp()) if hasattr(updated, 'timestamp') else 0
    return '/api/motorcycles/%d/image?v=%d' % (row['id'], version)

_latest_cache = {'at': 0.0, 'ids': set()}


def latest_ids():
    """IDs of the 6 most recently added motorcycles. Only these get the 'New' tag (cached for 60 seconds)."""
    if time.time() - _latest_cache['at'] > 60:
        rows = query('SELECT id FROM motorcycles ORDER BY created_at DESC, id DESC LIMIT 6')
        _latest_cache['ids'] = {row['id'] for row in rows}
        _latest_cache['at'] = time.time()
    return _latest_cache['ids']

def card(row):
    """Return the common shape used by homepage cards and motorcycle detail pages."""
    return {
        'id': row['id'],
        'url': '/motorcycles/%d' % row['id'],
        'brand': row['brand'],
        'model': row['model'],
        'model_year': row['model_year'],
        'rating_date': iso_value(row.get('rating_date')),
        'created_at': iso_value(row.get('created_at')),
        'engine_cc': row['engine_cc'],
        'stars': row['stars'],
        'is_new': row['id'] in latest_ids(),
        'image_url': image_url(row),
        'report_url': row['report_url'],
        'country': row['country'],
        'scores': {code: num(row.get(column)) for code, column in PILLAR_FIELDS.items()},
        'total_score': num(row.get('total_score')),
    }


def parse_engine_range(value):
    """Parse the website's cc format, for example '0-250', '251-500', or '1001-'."""
    if not value:
        return None, None
    low, separator, high = value.partition('-')
    if not separator:
        return None, None
    min_cc = int(low) if low.isdigit() else None
    max_cc = int(high) if high.isdigit() else None
    return min_cc, max_cc


def rating_filters():
    """Build a parameterised WHERE clause shared by results and count queries."""
    where = []
    args = []

    brand = (request.args.get('brand') or request.args.get('make') or '').strip()
    country = (request.args.get('country') or '').strip()
    model_query = (request.args.get('q') or request.args.get('model') or '').strip()
    cc_range = (request.args.get('cc') or '').strip()

    if brand:
        where.append('brand = %s')
        args.append(brand)
    if country:
        where.append('country = %s')
        args.append(country)
    if model_query:
        # Escape LIKE wildcards so the user's text is treated as a literal substring.
        escaped = model_query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        where.append('model LIKE %s')
        args.append('%' + escaped + '%')

    min_cc, max_cc = parse_engine_range(cc_range)
    # Also support the older min/max query parameter style if a caller sends it.
    if request.args.get('engineMin', '').isdigit():
        min_cc = int(request.args['engineMin'])
    if request.args.get('engineMax', '').isdigit():
        max_cc = int(request.args['engineMax'])
    if min_cc is not None:
        where.append('engine_cc >= %s')
        args.append(min_cc)
    if max_cc is not None:
        where.append('engine_cc <= %s')
        args.append(max_cc)

    return where, args


# ---------------------------------------------------------------------------
# Rate limiting (optional: skipped automatically if flask-limiter isn't installed).
# Set RATE_LIMIT=off to disable, or e.g. RATE_LIMIT="600 per minute" to change it.
# Counters live in memory, so each gunicorn worker keeps its own count.
# ---------------------------------------------------------------------------
limiter = None
_rate = os.getenv('RATE_LIMIT', '300 per minute')
if _rate.lower() != 'off':
    try:
        from flask_limiter import Limiter
        from flask_limiter.util import get_remote_address
        limiter = Limiter(get_remote_address, app=app, default_limits=[_rate], storage_uri='memory://')
    except ImportError:
        app.logger.warning('flask-limiter not installed: rate limiting is off.')


def rate_exempt(func):
    return limiter.exempt(func) if limiter else func


# ---------------------------------------------------------------------------
# Clean URLs: /about instead of /about.html. Old .html links redirect (301).
# ---------------------------------------------------------------------------
HIDDEN_PAGES = {'index', 'motorcycle'}  # served at / and /motorcycles/<id> instead


@app.before_request
def guard_and_clean_paths():
    path = request.path
    # Never serve hidden files such as .env or .git
    if any(part.startswith('.') for part in path.split('/') if part):
        abort(404)
    if path.endswith('.html'):
        clean = '/' if path in ('/index.html', 'index.html') else path[:-5]
        query_string = request.query_string.decode('utf-8', 'ignore')
        return redirect(clean + ('?' + query_string if query_string else ''), code=301)


# ---------------------------------------------------------------------------
# Security headers on every response.
# CSP starts in report-only mode so it can't break a page you haven't tested:
# open the browser console, fix anything it reports, then set CSP_ENFORCE=true.
# ---------------------------------------------------------------------------
CSP = '; '.join([
    "default-src 'self'",
    "script-src 'self'",
    "script-src-attr 'unsafe-inline'",   # inline onerror="..." handlers in the footer
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' data:",
    "connect-src 'self'",
    "frame-ancestors 'self'",
    "base-uri 'self'",
    "form-action 'self'",
])
CSP_HEADER = ('Content-Security-Policy'
              if os.getenv('CSP_ENFORCE', 'false').lower() in ('true', '1', 'yes')
              else 'Content-Security-Policy-Report-Only')


@app.after_request
def security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
    if request.is_secure:
        response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000')
    if response.mimetype == 'text/html':
        response.headers.setdefault(CSP_HEADER, CSP)
    return response


@app.get('/')
def home():
    return app.send_static_file('index.html')


@app.get('/<name>')
def page(name):
    """/about -> site/about.html. Other single-segment files (favicon.ico, robots.txt) still work."""
    if name not in HIDDEN_PAGES and re.fullmatch(r'[a-z0-9-]+', name) and (SITE / f'{name}.html').is_file():
        return app.send_static_file(f'{name}.html')
    return app.send_static_file(name)  # raises 404 if the file doesn't exist


@app.get('/motorcycles/<int:moto_id>')
def motorcycle_page(moto_id):
    # The detail page reads its data from /api/motorcycles/<id>.
    return app.send_static_file('motorcycle.html')


@app.get('/api/health')
@rate_exempt
def health():
    query('SELECT 1')
    return jsonify(status='ok')


@app.get('/api/ratings')
def ratings():
    """List ratings for the homepage and directory.

    Homepage examples:
      /api/ratings?limit=6&sort=created_desc
      /api/ratings?limit=8&sort=created_desc

    Directory example:
      /api/ratings?page=1&page_size=12&country=Malaysia&brand=Honda&q=NMAX&cc=0-250
    """
    where, args = rating_filters()
    where_sql = ' WHERE ' + ' AND '.join(where) if where else ''

    sort_key = request.args.get('sort', 'created_desc')
    order_sql = RATING_SORTS.get(sort_key, RATING_SORTS['created_desc'])

    # Total is the number of rows matching the filters, not just the current page.
    total_rows = query('SELECT COUNT(*) AS total FROM v_rating_cards' + where_sql, tuple(args))
    total = int(total_rows[0]['total']) if total_rows else 0

    page_value = request.args.get('page')
    page_size_value = request.args.get('page_size') or request.args.get('pageSize')
    is_paginated = page_value is not None or page_size_value is not None

    if is_paginated:
        page = max(1, min(request.args.get('page', 1, type=int) or 1, 1000000))
        try:
            requested_page_size = int(page_size_value or 12)
        except (TypeError, ValueError):
            requested_page_size = 12
        page_size = max(1, min(requested_page_size, 60))
        offset = (page - 1) * page_size
        sql = (
            'SELECT * FROM v_rating_cards' + where_sql +
            ' ORDER BY ' + order_sql + ' LIMIT %s OFFSET %s'
        )
        rows = query(sql, (*args, page_size, offset))
        return jsonify(
            count=len(rows),
            total=total,
            page=page,
            page_size=page_size,
            total_pages=max(1, (total + page_size - 1) // page_size),
            items=[card(row) for row in rows],
        )

    # Homepage calls use limit=6 and limit=8. Keep a safe cap for general callers.
    limit = request.args.get('limit', default=200, type=int)
    limit = max(1, min(limit or 200, 200))
    sql = 'SELECT * FROM v_rating_cards' + where_sql + ' ORDER BY ' + order_sql + ' LIMIT %s'
    rows = query(sql, (*args, limit))
    return jsonify(count=len(rows), total=total, items=[card(row) for row in rows])


@app.get('/api/motorcycles/<int:moto_id>')
def motorcycle_detail(moto_id):
    rows = query('SELECT * FROM v_rating_cards WHERE id = %s', (moto_id,))
    if not rows:
        abort(404)
    item = card(rows[0])
    pdf = query('SELECT report_pdf IS NOT NULL AS has_pdf FROM motorcycles WHERE id = %s', (moto_id,))
    item['report_pdf_url'] = ('/api/motorcycles/%d/report' % moto_id) if pdf and pdf[0]['has_pdf'] else None
    item['specs'] = query(
        'SELECT label, value FROM motorcycle_specs WHERE motorcycle_id = %s ORDER BY sort_order, id',
        (moto_id,),
    )
    item['features'] = query(
        'SELECT category, feature, availability FROM motorcycle_features '
        'WHERE motorcycle_id = %s ORDER BY sort_order, id',
        (moto_id,),
    )
    related = query(
        'SELECT * FROM v_rating_cards WHERE brand = %s AND id <> %s '
        'ORDER BY model_year DESC, id DESC LIMIT 3',
        (rows[0]['brand'], moto_id),
    )
    item['related'] = [card(row) for row in related]
    return jsonify(item)


@app.get('/api/motorcycles/<int:moto_id>/image')
def motorcycle_image(moto_id):
    rows = query(
        'SELECT image, image_mime FROM motorcycles WHERE id = %s AND image IS NOT NULL',
        (moto_id,),
    )
    if not rows:
        abort(404)
    response = Response(rows[0]['image'], mimetype=rows[0]['image_mime'] or 'application/octet-stream')
    response.headers['Cache-Control'] = 'public, max-age=86400'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response

@app.get('/api/motorcycles/<int:moto_id>/report')
def motorcycle_report(moto_id):
    rows = query(
        'SELECT m.report_pdf, b.name AS brand, m.model, m.model_year FROM motorcycles m '
        'JOIN brands b ON b.id = m.brand_id WHERE m.id = %s AND m.report_pdf IS NOT NULL',
        (moto_id,),
    )
    if not rows:
        abort(404)
    row = rows[0]
    name = re.sub(r'[^A-Za-z0-9]+', '-', '%s %s %s' % (row['brand'], row['model'], row['model_year'] or '')).strip('-')
    disposition = 'attachment' if request.args.get('download') else 'inline'
    response = Response(row['report_pdf'], mimetype='application/pdf')
    response.headers['Content-Disposition'] = '%s; filename="ASEAN-MAP-%s-report.pdf"' % (disposition, name)
    response.headers['Cache-Control'] = 'public, max-age=3600'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response

@app.get('/api/stats')
def stats():
    row = query(
        'SELECT (SELECT COUNT(*) FROM motorcycles) AS models, '
        '(SELECT COUNT(DISTINCT brand_id) FROM motorcycles) AS brands, '
        '(SELECT COUNT(*) FROM countries) AS countries'
    )[0]
    members = query(
        'SELECT c.name, c.iso_code, COUNT(m.id) AS models FROM countries c '
        'LEFT JOIN motorcycles m ON m.country_id = c.id '
        'GROUP BY c.id, c.name, c.iso_code ORDER BY c.name'
    )
    return jsonify(
        models=row['models'],
        brands=row['brands'],
        countries=row['countries'],
        launched=PROGRAMME_LAUNCHED,
        member_countries=members,
    )


@app.get('/api/brands')
def brands():
    rows = query('SELECT DISTINCT brand FROM v_rating_cards WHERE brand IS NOT NULL ORDER BY brand')
    return jsonify(items=[row['brand'] for row in rows])


@app.get('/api/countries')
def countries():
    rows = query('SELECT DISTINCT country FROM v_rating_cards WHERE country IS NOT NULL ORDER BY country')
    return jsonify(items=[row['country'] for row in rows])


@app.get('/api/pillars')
def pillars():
    rows = query('SELECT code, name, max_score, sort_order FROM pillars ORDER BY sort_order')
    return jsonify(items=[{**row, 'max_score': num(row['max_score'])} for row in rows])


@app.errorhandler(pymysql.MySQLError)
def db_error(err):
    app.logger.error('Database error: %s', err)
    return jsonify(error='database unavailable'), 503


@app.errorhandler(404)
def not_found(err):
    app.logger.warning('404 for %s (site folder: %s)', request.path, SITE)
    if request.path.startswith('/api/'):
        return jsonify(error='not found'), 404
    return Response(
        '<!doctype html><meta charset="utf-8"><title>Page not found</title>'
        '<body style="font-family:sans-serif;max-width:36rem;margin:4rem auto;padding:0 1rem">'
        '<h1>Page not found</h1><p>That page does not exist.</p><p><a href="/">Back to the homepage</a></p></body>',
        status=404, mimetype='text/html')


@app.errorhandler(500)
def server_error(err):
    app.logger.error('Server error: %s', err)
    return jsonify(error='internal server error'), 500


# Startup check: shows in the terminal (and Render's logs) so a wrong folder layout is obvious.
app.logger.warning('Serving site from: %s', SITE)
if not (SITE / 'index.html').is_file():
    app.logger.error('index.html NOT FOUND in %s. Put your site files in a folder called "site" next to "server".', SITE)


if __name__ == '__main__':
    app.run(host='127.0.0.1', port=int(os.getenv('PORT', 5000)), debug=False)