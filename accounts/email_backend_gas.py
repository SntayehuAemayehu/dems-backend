import logging
import requests
from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)


class GoogleScriptEmailBackend(BaseEmailBackend):
    def send_messages(self, email_messages):
        url = getattr(settings, 'GAS_MAIL_URL', '').strip()
        secret = getattr(settings, 'GAS_MAIL_SECRET', '').strip()
        if not url or not secret:
            logger.error('GAS_MAIL_URL or GAS_MAIL_SECRET is not set - email not sent')
            if not self.fail_silently:
                raise RuntimeError('GAS_MAIL_URL / GAS_MAIL_SECRET not set')
            return 0

        sent = 0
        for msg in email_messages:
            try:
                html = next((c for c, t in getattr(msg, 'alternatives', []) if t == 'text/html'), '')
                payload = {
                    'secret': secret,
                    'to': ','.join(msg.to),
                    'subject': msg.subject,
                    'body': msg.body,
                    'html': html,
                    'name': 'DEMS',
                }
                r = requests.post(url, json=payload, timeout=30, allow_redirects=True)
                data = r.json()
                if r.status_code == 200 and data.get('ok'):
                    sent += 1
                else:
                    raise RuntimeError(f'Apps Script error {r.status_code}: {str(data)[:300]}')
            except Exception as e:
                logger.error(f'Email send failed: {e}')
                if not self.fail_silently:
                    raise
        return sent