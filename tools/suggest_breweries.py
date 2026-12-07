"""Suggests breweries for the places in data/spots.json, from Wikidata.

Wikidata is CC0 (public domain), so names, places, coordinates and websites
from it can go into the app without conditions. The script only prints a
list to choose from; picking stays manual, as before: copy what you like
into data/spots.json, add the source to docs/beer-sources.md and run
tools/make_spots.py.

    python tools/suggest_breweries.py                    # every place
    python tools/suggest_breweries.py --empty            # only places without breweries
    python tools/suggest_breweries.py --spot Tokyo --spot Asia/Kolkata
    python tools/suggest_breweries.py --radius 200 --limit 20 --out suggestions.md

Breweries further away than --radius (km) from the city are not found; a
brewery anywhere in the same time zone would fit too (like Garage Project in
Wellington for Auckland), so try a bigger radius where little turns up.
Closed breweries (with a dissolution or closure date) are left out.
"""
import argparse
import json
import ssl
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

SOURCE = Path('data/spots.json')
ENDPOINT = 'https://query.wikidata.org/sparql'
# Wikidata asks for a descriptive User-Agent with a way to reach the project.
USER_AGENT = 'kein-bier-vor-vier-brewery-suggestions/1.0 (https://github.com/omphteliba/kein-bier-vor-vier)'

# Q131734 = brewery (with all its subclasses, e.g. microbrewery, brewpub).
# P625 coordinates, P856 website, P131 located in, P576 dissolved, P3999 closed.
# P17 country, P297 ISO code. The query runs in the order written
# (optimizer off): first the brewery types, then their items, then country
# and distance. Left to itself the endpoint starts from every item of the
# country or every place nearby and runs into its time limit.
QUERY = '''
SELECT ?item (SAMPLE(?label) AS ?name) (SAMPLE(?townLabel) AS ?town)
       (SAMPLE(?coord) AS ?where) (SAMPLE(?site) AS ?website) (MIN(?d) AS ?dist)
WHERE {
  hint:Query hint:optimizer "None" .
  { SELECT DISTINCT ?type WHERE { ?type wdt:P279* wd:Q131734 } }
  ?item wdt:P31 ?type .
  ?item wdt:P17 ?country .
  ?country wdt:P297 "%(country)s" .
  ?item wdt:P625 ?coord .
  BIND(geof:distance(?coord, "Point(%(lon)s %(lat)s)"^^geo:wktLiteral) AS ?d)
  FILTER(?d <= %(radius)s)
  FILTER NOT EXISTS { ?item wdt:P576 [] }
  FILTER NOT EXISTS { ?item wdt:P3999 [] }
  # Listed buildings (P1435) are mostly old brewery houses, not breweries.
  FILTER NOT EXISTS { ?item wdt:P1435 [] }
  OPTIONAL { ?item wdt:P856 ?site }
  OPTIONAL { ?item rdfs:label ?l1 . FILTER(LANG(?l1) = "%(lang)s") }
  OPTIONAL { ?item rdfs:label ?l2 . FILTER(LANG(?l2) = "en") }
  OPTIONAL { ?item rdfs:label ?l3 . FILTER(LANG(?l3) = "mul") }
  BIND(COALESCE(?l1, ?l2, ?l3) AS ?label)
  FILTER(BOUND(?label))
  OPTIONAL { ?item wdt:P131 ?townItem .
             OPTIONAL { ?townItem rdfs:label ?t1 . FILTER(LANG(?t1) = "%(lang)s") }
             OPTIONAL { ?townItem rdfs:label ?t2 . FILTER(LANG(?t2) = "en") } }
  BIND(COALESCE(?t1, ?t2) AS ?townLabel)
}
GROUP BY ?item
ORDER BY ?dist
LIMIT %(limit)s
'''


def tls_context():
    # Python on Windows reads the system certificate store, which can hold
    # expired roots; certifi's bundle is used instead when it is installed.
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


TLS = tls_context()


def ask(query):
    url = ENDPOINT + '?' + urllib.parse.urlencode({'query': query, 'format': 'json'})
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Accept': 'application/sparql-results+json'})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=90, context=TLS) as response:
                return json.load(response)['results']['bindings']
        except urllib.error.HTTPError as e:
            # 429: too many requests; 502-504: the endpoint is busy or timed out.
            if e.code not in (429, 502, 503, 504) or attempt == 2:
                raise
            time.sleep(int(e.headers.get('Retry-After', '10')))


def lat_lon(point):
    # "Point(13.4 52.5)" -> (52.5, 13.4)
    lon, lat = point.removeprefix('Point(').removesuffix(')').split()
    return round(float(lat), 2), round(float(lon), 2)


GENERIC = {'brauerei', 'bräu', 'brau', 'privatbrauerei', 'brewery', 'brewing', 'brewers', 'company', 'co',
           'beer', 'bier', 'brasserie', 'cervecería', 'cervejaria', 'the', 'ltd', 'inc', 'gmbh', 'ag'}


def key(name):
    """The distinctive part of a brewery name, so "Giesinger Bräu" matches "Giesinger Brauerei"."""
    words = [w.strip('.,&-()') for w in name.casefold().split()]
    words = [w for w in words if w and w not in GENERIC]
    return words[0] if words else name.casefold()


def suggestions(spot, radius, limit):
    rows = ask(QUERY % {'lat': spot['lat'], 'lon': spot['lon'], 'radius': radius, 'limit': limit, 'country': spot['country'],
                        'lang': 'de' if spot['country'] in ('DE', 'AT', 'CH') else 'en'})
    known = {key(b['name']) for b in spot['breweries']}
    result = []
    for row in rows:
        name = row['name']['value']
        lat, lon = lat_lon(row['where']['value'])
        result.append({
            'name': name,
            'town': row.get('town', {}).get('value', ''),
            'lat': lat,
            'lon': lon,
            'km': round(float(row['dist']['value'])),
            'website': row.get('website', {}).get('value', ''),
            'wikidata': row['item']['value'],
            'known': key(name) in known,
        })
    return result


def markdown(spot, found, radius):
    lines = [f"## {spot['city']} ({spot['country']}, {spot['zone']})", '']
    have = ', '.join(b['name'] for b in spot['breweries']) or 'keine'
    lines += [f'Schon in der App: {have}', '']
    if not found:
        return lines + [f'Nichts auf Wikidata im Umkreis von {radius} km.', '']
    lines += ['| | Brauerei | Ort | km | Lage | Website | Wikidata |', '|---|---|---|---|---|---|---|']
    for b in found:
        mark = '✓' if b['known'] else ''
        qid = b['wikidata'].rsplit('/', 1)[-1]
        lines.append(f"| {mark} | {b['name']} | {b['town']} | {b['km']} | {b['lat']}, {b['lon']} "
                     f"| {b['website']} | [{qid}]({b['wikidata']}) |")
    return lines + ['']


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--radius', type=int, default=100, help='search radius around the city in km (default 100)')
    parser.add_argument('--limit', type=int, default=15, help='suggestions per place (default 15)')
    parser.add_argument('--empty', action='store_true', help='only places that have no brewery yet')
    parser.add_argument('--spot', action='append', default=[], help='city name or zone id; can be repeated')
    parser.add_argument('--out', type=Path, help='write the Markdown here instead of printing it')
    args = parser.parse_args()

    spots = json.loads(SOURCE.read_text(encoding='utf-8'))['spots']
    if args.empty:
        spots = [s for s in spots if not s['breweries']]
    if args.spot:
        wanted = {w.casefold() for w in args.spot}
        spots = [s for s in spots if {s['city'].casefold(), s.get('cityEn', '').casefold(), s['zone'].casefold()} & wanted]
        if not spots:
            sys.exit('No place matches --spot; use a city name from data/spots.json or a zone id.')

    out = ['# Brauerei-Vorschläge aus Wikidata', '',
           f'Umkreis {args.radius} km, höchstens {args.limit} pro Ort. ✓ = schon in der App. '
           'Daten: Wikidata, CC0.', '']
    for i, spot in enumerate(spots):
        print(f"[{i + 1}/{len(spots)}] {spot['city']}", file=sys.stderr)
        out += markdown(spot, suggestions(spot, args.radius, args.limit), args.radius)
        time.sleep(1)  # be gentle with the public endpoint

    text = '\n'.join(out)
    if args.out:
        args.out.write_text(text, encoding='utf-8', newline='\n')
        print(f'wrote {args.out}', file=sys.stderr)
    else:
        sys.stdout.reconfigure(encoding='utf-8')
        print(text)


if __name__ == '__main__':
    main()
