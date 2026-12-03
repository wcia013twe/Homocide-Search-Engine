"""Investigation settings and provider-reported usage."""
import os
import json
from decimal import Decimal
from hashlib import sha256
from psycopg.types.json import Jsonb
from uuid import uuid4

from research_app.investigation_tasks import connection, read_connection


class ResearchAllowanceReached(RuntimeError):
    """A normal handoff to review, rather than a failed investigation."""


def settings(actor):
    with read_connection() as conn:
        row = conn.execute('SELECT search_provider, model_endpoint FROM research_usage_settings WHERE actor=%s', [actor]).fetchone()
    return row or {'search_provider': 'Exa', 'model_endpoint': os.environ.get('HR_RESEARCH_MODEL_ENDPOINT', '')}


def save_settings(actor, provider, endpoint):
    if provider not in ('Exa', 'Brave') or not endpoint.strip():
        raise ValueError('Choose a provider and enter a model endpoint.')
    with connection() as conn:
        conn.execute('''INSERT INTO research_usage_settings(actor,search_provider,model_endpoint) VALUES (%s,%s,%s)
            ON CONFLICT(actor) DO UPDATE SET search_provider=excluded.search_provider, model_endpoint=excluded.model_endpoint''',
            [actor, provider, endpoint.strip()])


def begin_call(investigation_id, kind, provider, reservation=None):
    call_id = str(uuid4())
    reservation = reservation or {}
    with connection() as conn:
        conn.execute('''INSERT INTO research_usage_calls(id,investigation_id,kind,provider,reserved_tokens,reserved_cost_usd,pricing_snapshot)
            VALUES (%s,%s,%s,%s,%s,%s,%s)''',
            [call_id, investigation_id, kind, provider, reservation.get('tokens'), reservation.get('cost'),
             Jsonb(reservation['pricing']) if reservation.get('pricing') else None])
    return call_id


def check_allowance(investigation_id, kind, request=None, *, final_coding=False):
    """Bound calls and conservatively reserve tokens, including unmetered attempts."""
    with read_connection() as conn:
        row = conn.execute('''SELECT count(*) AS calls,
            coalesce(sum(coalesce(input_tokens+output_tokens,reserved_tokens,116000)),0) AS tokens,
            coalesce(sum(coalesce(cost_usd,reserved_cost_usd)),0) AS cost,
            count(*) FILTER (WHERE cost_usd IS NULL AND reserved_cost_usd IS NULL) AS unpriced
            FROM research_usage_calls WHERE investigation_id=%s AND kind=%s''',
            [investigation_id, kind]).fetchone()
        rates = conn.execute('''SELECT p.input_price,p.output_price FROM investigation_tasks t
            JOIN research_model_prices p ON p.actor=t.actor AND p.endpoint=t.model_endpoint WHERE t.id=%s''',
            [investigation_id]).fetchone() if kind == 'model' else None
    limit = (24 if final_coding else 23) if kind == 'model' else 7
    input_reserve = len(json.dumps(request or {}).encode('utf-8')) + 1024
    output_reserve = (request or {}).get('max_tokens', 0)
    reserve = input_reserve + output_reserve if kind == 'model' else 0
    token_limit = 500000 if final_coding else 436000
    if row['calls'] >= limit or (kind == 'model' and row['tokens'] + reserve > token_limit):
        raise ResearchAllowanceReached('Research usage allowance reached. Review saved findings before continuing.')
    reservation = {'tokens': reserve}
    if rates:
        pricing = {key: str(rates[key]) for key in ('input_price', 'output_price')}
        pricing['version'] = sha256(json.dumps(pricing, sort_keys=True).encode()).hexdigest()
        cost = (Decimal(pricing['input_price']) * input_reserve + Decimal(pricing['output_price']) * output_reserve) / 1000000
        limit = Decimal(os.environ.get('HR_RESEARCH_MODEL_BUDGET_USD', '5'))
        if not limit.is_finite() or limit <= 0:
            raise ValueError('Model budget must be a positive finite dollar amount.')
        coding_reserve = ((Decimal(pricing['input_price']) * 56000 + Decimal(pricing['output_price']) * 8000)
                          / 1000000) if not final_coding else Decimal(0)
        if row['unpriced'] or row['cost'] + cost + coding_reserve > limit:
            raise ResearchAllowanceReached('Configured-price model allowance reached or earlier cost is unknown. Review saved findings.')
        reservation.update(cost=cost, pricing=pricing)
    return reservation


def finish_call(call_id, cost=None, usage=None):
    usage = usage or {}
    with connection() as conn:
        pricing = conn.execute('SELECT pricing_snapshot FROM research_usage_calls WHERE id=%s', [call_id]).fetchone()
        if pricing and pricing['pricing_snapshot'] and usage.get('prompt_tokens') is not None and usage.get('completion_tokens') is not None:
            rates = pricing['pricing_snapshot']
            cost = (Decimal(rates['input_price']) * usage['prompt_tokens'] +
                    Decimal(rates['output_price']) * usage['completion_tokens']) / 1000000
        conn.execute('UPDATE research_usage_calls SET cost_usd=%s,input_tokens=%s,output_tokens=%s WHERE id=%s',
                     [cost, usage.get('prompt_tokens'), usage.get('completion_tokens'), call_id])


def runs(actor, days, *, limit=50, offset=0):
    with read_connection() as conn:
        rows = conn.execute('''WITH usage_rows AS (
            SELECT t.id,t.query,t.created_at,t.status,t.search_provider,t.model_endpoint,
            count(c.id) FILTER (WHERE c.kind='search' AND c.provider='Exa') AS calls,
            count(c.cost_usd) FILTER (WHERE c.kind='search' AND c.provider='Exa') AS priced_calls,
            sum(c.cost_usd) FILTER (WHERE c.kind='search' AND c.provider='Exa') AS cost,
            count(c.id) FILTER (WHERE c.kind='model') AS model_calls,
            count(c.cost_usd) FILTER (WHERE c.kind='model' AND c.pricing_snapshot IS NOT NULL) AS model_priced_calls,
            sum(c.cost_usd) FILTER (WHERE c.kind='model' AND c.pricing_snapshot IS NOT NULL) AS model_recorded_cost,
            count(c.id) FILTER (WHERE c.kind='model' AND c.provider=t.model_endpoint AND c.input_tokens IS NOT NULL AND c.output_tokens IS NOT NULL) AS metered_calls,
            sum(c.input_tokens) FILTER (WHERE c.kind='model' AND c.provider=t.model_endpoint AND c.input_tokens IS NOT NULL AND c.output_tokens IS NOT NULL) AS input_tokens,
            sum(c.output_tokens) FILTER (WHERE c.kind='model' AND c.provider=t.model_endpoint AND c.input_tokens IS NOT NULL AND c.output_tokens IS NOT NULL) AS output_tokens
            FROM investigation_tasks t LEFT JOIN research_usage_calls c ON c.investigation_id=t.id
            WHERE t.actor=%s AND t.created_at >= current_date - ((%s - 1) * interval '1 day')
            GROUP BY t.id
        ), summary AS (
            SELECT count(*) AS total,
                count(*) FILTER (WHERE status IN ('awaiting_review','finished','failed','interrupted')) AS completed,
                count(*) FILTER (WHERE status IN ('awaiting_review','finished')) AS successes,
                sum(cost) FILTER (WHERE search_provider='Exa') AS exa_cost,
                sum(priced_calls) FILTER (WHERE search_provider='Exa') AS exa_priced,
                bool_or(calls=0 OR priced_calls<calls) FILTER (WHERE search_provider='Exa') AS exa_partial
            FROM usage_rows
        ), page AS (
            SELECT * FROM usage_rows ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s
        )
        SELECT page.*, summary.* FROM summary LEFT JOIN page ON TRUE
        ORDER BY page.created_at DESC,page.id DESC''', [actor, days, limit, offset]).fetchall()
    summary = {key: rows[0][key] for key in
               ('total', 'completed', 'successes', 'exa_cost', 'exa_priced', 'exa_partial')}
    return [row for row in rows if row['id'] is not None], summary



def model_prices(actor):
    with read_connection() as conn:
        rows = conn.execute('SELECT endpoint, input_price, output_price FROM research_model_prices WHERE actor=%s', [actor]).fetchall()
    return {row['endpoint']: row for row in rows}


def save_model_price(actor, endpoint, input_price, output_price):
    from decimal import Decimal, InvalidOperation
    try:
        rates = [Decimal(str(value)) for value in (input_price, output_price)]
        if not all(rate.is_finite() and rate >= 0 for rate in rates):
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError('Enter valid nonnegative prices.')
    if not endpoint.strip():
        raise ValueError('Enter a model endpoint.')
    with connection() as conn:
        conn.execute('''INSERT INTO research_model_prices(actor, endpoint, input_price, output_price)
            VALUES (%s,%s,%s,%s) ON CONFLICT(actor,endpoint) DO UPDATE
            SET input_price=excluded.input_price, output_price=excluded.output_price''',
            [actor, endpoint.strip(), *rates])
