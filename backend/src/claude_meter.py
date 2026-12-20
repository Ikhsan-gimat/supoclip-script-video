"""Reserve estimated spend before individual Claude gateway HTTP attempts."""
import json
import os
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import text
from .database import AsyncSessionLocal


def setting(name):
    value = Decimal(os.getenv(name) or '0')
    if not value.is_finite() or value < 0:
        raise ValueError(f'Invalid {name}')
    return value


async def reserve(request):
    if not request.url.path.endswith('/chat/completions'):
        return
    body = await request.aread()
    payload = json.loads(body)
    model = payload.get('model', '')
    family = next((f for f in ('haiku', 'sonnet') if f in model.lower()), None)
    if not family:
        return
    limit = setting('CLAUDE_SPEND_LIMIT_USD')
    prefix = 'CLAUDE_' + family.upper()
    rate_in = setting(prefix + '_INPUT_PER_M')
    rate_out = setting(prefix + '_OUTPUT_PER_M')
    if limit and (not rate_in or not rate_out or payload.get('stream')):
        raise RuntimeError('Claude spending limit requires prices and non-streaming responses')
    output = payload.get('max_completion_tokens') or payload.get('max_tokens')
    if limit and not output:
        raise RuntimeError('Claude spending limit requires an output token cap')
    estimate = ((len(body) + 1024) * rate_in + (output or 0) * rate_out) / 1000000
    key = str(uuid4())
    async with AsyncSessionLocal() as db:
        await db.execute(text('SELECT pg_advisory_xact_lock(49373612)'))
        if limit:
            used = (await db.execute(text('SELECT COALESCE(sum(cost),0) FROM claude_usage'))).scalar_one()
            if used + estimate > limit:
                raise RuntimeError('Configured Claude spending limit reached')
        await db.execute(text('INSERT INTO claude_usage(id,model,cost) VALUES (:id,:model,:cost)'),
                         dict(id=key, model=model, cost=estimate))
        await db.commit()
    request.extensions['supoclip_usage'] = (key, rate_in, rate_out)


async def settle(response):
    reservation = response.request.extensions.get('supoclip_usage')
    if not reservation or not response.is_success or 'json' not in response.headers.get('content-type',''):
        return
    await response.aread()
    usage = response.json().get('usage') or {}
    incoming, outgoing = usage.get('prompt_tokens'), usage.get('completion_tokens')
    if not all(isinstance(n, int) and n >= 0 for n in (incoming, outgoing)):
        return
    key, rate_in, rate_out = reservation
    async with AsyncSessionLocal() as db:
        await db.execute(text('UPDATE claude_usage SET input_tokens=:i, output_tokens=:o, cost=:cost WHERE id=:id'),
                         dict(id=key, i=incoming, o=outgoing, cost=(incoming*rate_in + outgoing*rate_out)/1000000))
        await db.commit()
