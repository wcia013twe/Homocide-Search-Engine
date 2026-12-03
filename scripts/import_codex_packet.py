"""Import a Codex research draft as a finished investigation awaiting case review."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from research_app import evidence_registry as registry
from research_app.codex_packet import check
from research_app.collaboration import CaseStore
from research_app.evidence import attributed_claim, source_record
from research_app.investigation_tasks import connection, database_configured
from research_app.search_audit import _json_bytes, _write_json


def prepare(packet, run_id, volume):
    if not run_id.strip():
        raise ValueError('Supply a stable run ID.')
    review = check(packet)
    lead = packet['lead_context']
    for key in ('lead_id', 'state', 'county', 'victim_name', 'incident_date', 'source_url', 'locator'):
        if not isinstance(lead.get(key), str) or not lead[key].strip():
            raise ValueError(f'Missing lead context: {key}')
    if not packet.get('searches') or not packet.get('stopping_reason'):
        raise ValueError('Import requires a search history and stopping reason.')
    investigation = str(uuid5(NAMESPACE_URL, 'codex-investigation/' + lead['lead_id'] + '/' + run_id))
    digest = sha256(_json_bytes(packet)).hexdigest()
    sources = {}
    for key, item in packet['sources'].items():
        artifact_id = registry.identity(investigation, digest, key)
        path = Path(volume) / 'raw/source_documents/codex' / (artifact_id + '.json')
        sources[key] = source_record(key, url=item['url'], text=item['text'], title=item.get('title'),
            retrieved_at=item.get('retrieved_at'), retrieval_status='retrieved', evidence_kind='source_text',
            source_type=item.get('source_type', 'unclassified'), artifact_path=path.as_posix())
        for metadata in ('locator', 'note', 'capture_scope'):
            if metadata in item:
                sources[key][metadata] = item[metadata]
    profile = deepcopy(packet['profile'])
    for field in profile.values():
        for i, claim in enumerate(field.get('claims', [])):
            text, passage = sources[claim['source_id']]['text'], claim['passage']
            if not claim.get('locator') and text.find(passage) != text.rfind(passage):
                raise ValueError('Repeated passage requires an explicit exact offset locator.')
            field['claims'][i] = attributed_claim(claim, sources)
    coded = review['coded_fields']
    for value in coded.values():
        value.pop('claims', None)  # Projection reads these from the attributed profile.
    history = [item if isinstance(item, dict) else {'query': item} for item in packet['searches']]
    if any(not isinstance(item.get('query'), str) for item in history):
        raise ValueError('Each search must identify the query.')
    state = dict(status='finished', sources=sources, profile=profile, coded_fields=coded,
                 coding_review=review['coding_review'], search_history=history,
                 stop_reason=packet['stopping_reason'], lead_context=lead,
                 gaps=[dict(field=k, reason=v['reason']) for k, v in coded.items() if v['status'] != 'Reported'],
                 codex_import=dict(packet_sha256=digest, run_id=run_id,
                                   audit={k: v for k, v in packet.items() if k not in ('sources','profile','decision')}))
    return investigation, registry.prepare_state(investigation, state)


def store_capture(source):
    path = Path(source['artifact_path'])
    payload = {'source': source}
    if path.as_posix().startswith('/Volumes/'):
        from databricks.sdk.errors import AlreadyExists, ResourceAlreadyExists
        from databricks.sdk import WorkspaceClient
        try:
            _write_json(path, payload)
            return
        except (AlreadyExists, ResourceAlreadyExists):
            with WorkspaceClient().files.download(path.as_posix()).contents as stream:
                if stream.read() != _json_bytes(payload):
                    raise ValueError('Existing capture differs from this source version.')
    else:
        _write_json(path, payload)


def import_state(investigation, state, actor, document_store=None):
    lead = state['lead_context']
    with connection() as conn, conn.transaction():
        row = conn.execute('SELECT * FROM research_leads WHERE lead_id=%s FOR UPDATE', [lead['lead_id']]).fetchone()
        if not row or any(row[k] != lead[k] for k in ('victim_name', 'county', 'state')) or str(row['year']) != lead['incident_date'][:4]:
            raise ValueError('Published lead is missing or differs from the submitted handoff.')
        previous = conn.execute('SELECT case_id,snapshot FROM research_case_investigations WHERE investigation_id=%s',
                                [investigation]).fetchone()
        if previous:
            if previous['snapshot'].get('codex_import', {}).get('packet_sha256') != state['codex_import']['packet_sha256']:
                raise ValueError('Run ID already used for a different packet.')
            return previous['case_id'], False
        target = conn.execute('SELECT id FROM research_cases WHERE lead_id=%s', [lead['lead_id']]).fetchone()
        case_id = target['id'] if target else None
        if lead.get('case_id') and lead['case_id'] != case_id:
            raise ValueError('Supplied case differs from the published lead case.')
        for source in state['sources'].values():
            store_capture(source)
        state = registry.persist_state(investigation, state, actor=actor, conn=conn, document_store=document_store)
        query = f"Codex case research: {lead['victim_name']}, {lead['county']} County, {lead['state']}"
        conn.execute("""INSERT INTO investigation_tasks(id,actor,query,status,stage,heartbeat_at)
                     VALUES (%s,%s,%s,'finished','codex_import',now())""", [investigation, actor, query])
        case_id = CaseStore(actor)._link_snapshot(conn, {'id': investigation, 'actor': actor, 'query': query},
                                                  state, case_id, 'Imported Codex research for case review')
        if target is None:
            conn.execute('UPDATE research_cases SET lead_id=%s,title=%s WHERE id=%s',
                         [lead['lead_id'], lead['victim_name'], case_id])
        return case_id, True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('packet', type=Path)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    packet = json.loads(args.packet.read_text(encoding='utf-8-sig'))
    if args.apply and not database_configured():
        from scripts.run_deployed_local import configure
        configure()
    volume = os.environ['HR_SEARCH_AUDIT_VOLUME'] if args.apply else 'dry-run'
    investigation, state = prepare(packet, args.run_id, volume)
    result = dict(investigation_id=investigation, fields=len(state['coded_fields']), sources=len(state['sources']))
    if args.apply:
        from databricks.sdk import WorkspaceClient
        actor = WorkspaceClient().current_user.me().user_name
        result['case_id'], result['inserted'] = import_state(investigation, state, actor)
    print(json.dumps(result))


if __name__ == '__main__':
    main()
