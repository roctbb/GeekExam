import os
from dotenv import load_dotenv

load_dotenv()

SECRET_KEY = os.getenv('SECRET_KEY', 'dev-secret')
DEBUG = os.getenv('DEBUG', 'false').lower() == 'true'
PORT = int(os.getenv('PORT', 8085))

CONNECTION_STRING = os.getenv('CONNECTION_STRING', 'postgresql+psycopg2://user:pass@localhost:5432/geekexam')
CELERY_BROKER = os.getenv('CELERY_BROKER', 'redis://localhost:6379/0')
REDIS_URL = os.getenv('REDIS_URL', CELERY_BROKER)

GEEKCLASS_HOST = os.getenv('GEEKCLASS_HOST', 'https://codingprojects.ru')
JWT_SECRET = os.getenv('JWT_SECRET')
COURSE_PLANNER_SECRET = os.getenv('COURSE_PLANNER_SECRET')
GEEKEXAM_COURSE_ACCESS_SECRET = os.getenv('GEEKEXAM_COURSE_ACCESS_SECRET', '')
GEEKEXAM_ALERT_SECRET = os.getenv('GEEKEXAM_ALERT_SECRET', '')
AUTH_URL = GEEKCLASS_HOST + '/insider/jwt?redirect_url='

CALLBACK_BASE_URL = os.getenv('CALLBACK_BASE_URL', 'http://localhost:8085')
FRONTEND_URL = os.getenv('FRONTEND_URL', 'http://localhost:5173')
GUARD_URL = os.getenv('GUARD_URL', '').rstrip('/')
GUARD_SERVICE_SECRET = os.getenv('GUARD_SERVICE_SECRET', '')

# Execution clients have independent signing keys; JWT_SECRET remains login-only.
GEEKEXECUTOR_URL = os.getenv('GEEKEXECUTOR_URL', 'http://geekexecutor:8086').rstrip('/')
GEEKEXECUTOR_SOCKET_URL = os.getenv('GEEKEXECUTOR_SOCKET_URL', GEEKEXECUTOR_URL).rstrip('/')
GEEKEXECUTOR_SECRET = os.getenv('GEEKEXECUTOR_SECRET', '')
EXECUTOR_CALLBACK_BASE_URL = os.getenv('EXECUTOR_CALLBACK_BASE_URL', CALLBACK_BASE_URL).rstrip('/')
EXECUTOR_STORAGE_DIR = os.getenv('EXECUTOR_STORAGE_DIR', os.path.join(os.path.dirname(__file__), 'instance', 'executor'))

# Same S3 connection names as GeekStorage; recordings must use a PRIVATE prefix/bucket.
S3_ENDPOINT_URL = os.getenv('S3_ENDPOINT_URL')
S3_BUCKET = os.getenv('S3_BUCKET', '')
S3_ACCESS_KEY_ID = os.getenv('S3_ACCESS_KEY_ID')
S3_SECRET_ACCESS_KEY = os.getenv('S3_SECRET_ACCESS_KEY')
S3_REGION = os.getenv('S3_REGION', 'ru-central1')
SCREEN_S3_PREFIX = os.getenv('SCREEN_S3_PREFIX', 'geekexam/recordings').strip('/')
SCREEN_SPOOL_DIR = os.getenv('SCREEN_SPOOL_DIR', os.path.join(os.path.dirname(__file__), 'instance', 'recordings'))
SCREEN_SPOOL_MAX_BYTES = int(os.getenv('SCREEN_SPOOL_MAX_BYTES', str(10 * 1024**3)))
SCREEN_RETENTION_DAYS = int(os.getenv('SCREEN_RETENTION_DAYS', '90'))
