'''
sqlhelpers
==========

This module provides functions for SQL string manipulation that I need often.
Most importantly, creating the right number of ? for binding insert / update
statements.
'''
import functools
import re
import sqlite3
import types

from voussoirkit import vlogging

log = vlogging.get_logger(__name__)

_CREATE_TABLE_PATTERN = re.compile(
    r'^(?P<head>(?:\s|--[^\n]*\n)*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?)'
    r'(?P<name>"(?:[^"]|"")+"|`[^`]+`|\[[^\]]+\]|[^\s(]+)',
    flags=re.IGNORECASE,
)

class Inject:
    '''
    When making UPDATE or DELETE statements, you may wish to use WHERE clauses
    that are not simply data values, such as sqlite function calls. When making
    your pairs dict for update_filler or delete_filler, you can let the value of
    a pair be an Inject class with a string, and that string will be directly
    injected into the query.

    You should not use an Inject for any user-provided strings, but you could
    let the user pick between two different Injects prepared by you.

    >>> pairs = {
    ...     'domain': 'example.com',
    ...     'url': sqlhelpers.Inject('REPLACE(url, "http://", "https://")'),
    ... }
    >>> sqlhelpers.update_filler(pairs=pairs, where_key='domain')
    ('SET url = REPLACE(url, "http://", "https://") WHERE domain == ?', ['example.com'])
    '''
    def __init__(self, string):
        self.string = string

def delete_filler(pairs):
    '''
    Manually aligning the bindings for DELETE statements is annoying.
    Given a dictionary of {column: value}, return the "WHERE ..." portion of
    the query and the bindings in the correct order.

    >>> pairs={'test': 'toast', 'ping': 'pong'}
    >>> delete_filler(pairs)
    ('WHERE test == ? AND ping == ?', ['toast', 'pong'])

    In context:
    (qmarks, bindings) = delete_filler(pairs)
    query = f'DELETE FROM table {qmarks}'
    cur.execute(query, bindings)
    '''
    qmarks = []
    bindings = []
    for (key, value) in pairs.items():
        if isinstance(value, Inject):
            qmarks.append(f'{key} == {value.string}')
        else:
            qmarks.append(f'{key} == ?')
            bindings.append(value)
    qmarks = ' AND '.join(qmarks)
    qmarks = f'WHERE {qmarks}'
    return (qmarks, bindings)

def insert_filler(pairs):
    '''
    Manually aligning the bindings for INSERT statements is annoying.
    Given a dictionary of {column: value}, return the question marks and the
    list of bindings in the right order.

    >>> insert_filler({'score': 20, 'id': '1111', 'name': 'James'})
    ('(id, name, score) VALUES (?, ?, ?)', ['1111', 'James', 20])

    In context:
    (qmarks, bindings) = insert_filler(pairs)
    query = f'INSERT INTO table {qmarks}'
    cur.execute(query, bindings)
    '''
    column_names = []
    bindings = []
    for (key, value) in pairs.items():
        column_names.append(key)
        bindings.append(value)

    column_names = ', '.join(column_names)
    qmarks = '?' * len(pairs)
    qmarks = ', '.join(qmarks)
    qmarks = f'({column_names}) VALUES ({qmarks})'
    return (qmarks, bindings)

def update_filler(pairs, where_key):
    '''
    Manually aligning the bindings for UPDATE statements is annoying.
    Given a dictionary of {column: value} as well as the name of the column
    to be used as the WHERE, return the "SET ..." portion of the query and the
    bindings in the correct order.

    If the where_key needs to be reassigned also, let its value be a 2-tuple
    where [0] is the current value used for WHERE, and [1] is the new value
    used for SET.

    >>> pairs={'id': '1111', 'name': 'James', 'score': 20},
    >>> where_key='id'
    >>> update_filler(pairs, where_key)
    ('SET name = ?, score = ? WHERE id == ?', ['James', 20, '1111'])

    Example:
    >>> pairs={'filepath': ('/oldplace', '/newplace')},
    >>> where_key='filepath'
    >>> update_filler(pairs, where_key)
    ('SET filepath = ? WHERE filepath == ?', ['/newplace', '/oldplace'])

    In context:
    (qmarks, bindings) = update_filler(data, where_key)
    query = f'UPDATE table {qmarks}'
    cur.execute(query, bindings)
    '''
    pairs = pairs.copy()
    if isinstance(where_key, tuple):
        wheres = {k: pairs.pop(k) for k in where_key}
    else:
        wheres = {where_key: pairs.pop(where_key)}

    for (where_key, where_value) in wheres.items():
        if isinstance(where_value, tuple):
            (wheres[where_key], pairs[where_key]) = where_value
        if isinstance(where_value, dict):
            wheres[where_key] = where_value['old']
            pairs[where_key] = where_value['new']

    if len(pairs) == 0:
        raise ValueError('No pairs left after where_key.')

    qmarks = []
    bindings = []
    for (key, value) in pairs.items():
        if isinstance(value, Inject):
            qmarks.append(f'{key} = {value.string}')
        else:
            qmarks.append(f'{key} = ?')
            bindings.append(value)

    wheres = list(wheres.items())
    bindings.extend(value for (key, value) in wheres)
    wheres = ' AND '.join(f'{key} = ?' for (key, value) in wheres)
    setters = ', '.join(qmarks)
    qmarks = f'SET {setters} WHERE {wheres}'
    return (qmarks, bindings)

####################################################################################################

def _extract_create_table_name(create_table_statement):
    match = _CREATE_TABLE_PATTERN.match(create_table_statement)
    if not match:
        raise ValueError(f'Could not find the table name in {create_table_statement!r}.')
    return _unquote_identifier(match.group('name'))

def _quote_identifier(name):
    name = name.replace('"', '""')
    return f'"{name}"'

def _rename_create_table(create_table_statement, new_name):
    # Validates that there is a name to replace.
    _extract_create_table_name(create_table_statement)
    replacement = lambda match: match.group('head') + _quote_identifier(new_name)
    return _CREATE_TABLE_PATTERN.sub(replacement, create_table_statement, count=1)

def _unquote_identifier(name):
    if name[0] == '"' and name[-1] == '"':
        return name[1:-1].replace('""', '"')
    if (name[0], name[-1]) in {('`', '`'), ('[', ']')}:
        return name[1:-1]
    return name

def _remove_script_comments(script):
    lines = []
    for line in script.splitlines():
        if re.match(r'^\s*--', line):
            continue
        lines.append(line)
    return '\n'.join(lines)

def assert_user_version(connection, target_version):
    current_version = connection.execute('PRAGMA user_version').fetchone()[0]
    if current_version != target_version:
        raise ValueError(f'Database user_version {current_version} should be {target_version}.')

def executescript(conn, script):
    '''
    The problem with Python's default executescript is that it executes a
    commit before running your script. If I wanted a commit I'd write one!
    '''
    statements = split_statements(script)
    cur = conn.cursor()
    for statement in statements:
        cur.execute(statement)
    cur.close()

def foreign_key_check(connection):
    violations = connection.execute('PRAGMA foreign_key_check').fetchall()
    if not violations:
        return

    text = ', '.join(
        f'{table} rowid {rowid} -> {parent}'
        for (table, rowid, parent, fkid) in violations[:10]
    )
    raise RuntimeError(f'Found {len(violations)} foreign key violations: {text}.')

def hex_byte(byte):
    '''
    Return the hex string for this byte. 00-ff.
    '''
    if byte not in range(0, 256):
        raise ValueError(byte)
    return hex(byte)[2:].rjust(2, '0')

def literal(item):
    '''
    Return a string depicting the SQL literal for this item.

    >>> literal(0)
    "0"

    >>> literal('hello')
    "'hello'"

    >>> literal(b'hello')
    "X'68656c6c6f'"

    >>> literal([3, 'hi'])
    "(3, 'hi')"
    '''
    if item is None:
        return 'NULL'

    elif isinstance(item, bool):
        return f'{int(item)}'

    elif isinstance(item, int):
        return f'{item}'

    elif isinstance(item, float):
        return f'{item:f}'

    elif isinstance(item, str):
        item = item.replace("'", "''")
        return f"'{item}'"

    elif isinstance(item, bytes):
        item = ''.join(hex_byte(byte) for byte in item)
        return f"X'{item}'"

    elif isinstance(item, (list, tuple, set, types.GeneratorType)):
        return listify(item)

    else:
        raise ValueError(f'Unrecognized type {type(item)} {item}.')

def listify(items):
    output = ', '.join(literal(item) for item in items)
    output = f'({output})'
    return output

def split_statements(script):
    script = _remove_script_comments(script)
    statements = []
    start_index = 0
    for semicolon in re.finditer(';', script):
        statement = script[start_index:semicolon.end()]
        if sqlite3.complete_statement(statement):
            statements.append(statement.strip())
            start_index = semicolon.end()

    remainder = script[start_index:]
    if remainder:
        statements.append(remainder)

    return statements
