"""Training-only check descriptions; never export assertion values or tracebacks."""
import hashlib


def check_record(description, passed):
    if not isinstance(description, str) or not description.strip():
        raise ValueError('Official check has no requirement description')
    description = ' '.join(description.split())
    return {'check_id': 'check_' + hashlib.sha256(description.encode()).hexdigest(),
            'description': description, 'passed': passed}


def training_checks(payload):
    """The ID follows the requirement, independent of ordering and outcome."""
    records = []
    for key, passed in [('passes', True), ('failures', False)]:
        rows = payload.get(key, [])
        if not isinstance(rows, list):
            raise ValueError('Malformed official evaluation checks')
        for row in rows:
            if not isinstance(row, dict) or not row.get('requirement'):
                # Older transports sometimes provide counts/placeholders only.
                return []
            records.append(check_record(row['requirement'], passed))
    if len({r['check_id'] for r in records}) != len(records):
        raise ValueError('Ambiguous duplicate official requirement')
    return sorted(records, key=lambda r: r['check_id'])
