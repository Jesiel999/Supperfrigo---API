from contextlib import closing, contextmanager

from database.mysql_connection import connection_mysql


@contextmanager
def connection():
    with closing(connection_mysql()) as conn:
        yield conn


@contextmanager
def cursor(dictionary=True):
    with connection() as conn:
        with closing(conn.cursor(dictionary=dictionary)) as cur:
            yield conn, cur
