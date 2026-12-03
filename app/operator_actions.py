"""Explicit operator decisions. No OCR, DDL, or retrospective validation."""
import hashlib,json,re
import store
from material_categories import category_names

GENERIC={'ok','listo','revisado','correcto','confirmado','si','todo','bien','ya','hecho','verificado','sin','observaciones'}
def evidence_reason(value):
    words=re.findall(r'\w+',str(value or '').casefold())
    reference=re.search(r'p[aá]g|folio|gu[ií]a|dte|xml|recepci[oó]n|despacho|acta|archivo|\.pdf|original|correo|bit[aá]cora',str(value or ''),re.I)
    if len(str(value or '').strip())<30 or len(words)<6 or len(set(words)-GENERIC)<4 or not reference:
        raise ValueError('Falta evidencia suficiente: explica qué documento y página cotejaste, qué comprobaste y por qué respalda la decisión. No basta Ok, Listo o Revisado.')
    return value.strip()

def checked_correct_guide(db,*args,**kwargs):
    if kwargs.get('date_conflict_note'):
        evidence_reason(kwargs['date_conflict_note'])
    if kwargs.get('documentary_note'):
        evidence_reason(kwargs['documentary_note'])
    return store.correct_guide(db,*args,**kwargs)

def checked_confirm_emission_date(db,lot,key,expected,actor,value,evidence,**kwargs):
    evidence_reason(evidence)
    return store.confirm_emission_date(db,lot,key,expected,actor,value,evidence,**kwargs)

def checked_change(db,rid,version,actor,edits=None,action='guardar',duplicate_note='',**kwargs):
    if action == 'eliminar':
        evidence_reason(duplicate_note)
    if action == 'aprobar' or (action == 'guardar' and edits):
        row = db.execute(
            'select r.*,p.lot,p.source,p.number,p.digest from records r join pages p on p.id=r.page_id where r.id=?',
            (rid,)).fetchone()
        if row:
            data = json.loads(row['data'])
            if action == 'aprobar' and any(
                m['Ámbito'] == 'Este lote' for m in store.duplicate_matches(db, row, data)
            ):
                raise ValueError('Resuelve primero el posible duplicado con la decisión documental y los registros que se conservarán.')
            if edits and store.guide_evidence_fields(({'row':row, 'data':data},), edits):
                evidence_reason(duplicate_note)
    return store.change(db,rid,version,actor,edits,action,duplicate_note,**kwargs)

def checked_resolve_document(db,lot,eid,actor,reason,**kwargs):
    evidence_reason(reason)
    return store.resolve_document(db,lot,eid,actor,reason,**kwargs)

def duplicate_fingerprint(row,data):
    keys=('gd','issuer','date','origin','dest','desc','signed','unit','requires_individual_review')
    return hashlib.sha256(store.dump({'fields':{k:data.get(k) for k in keys},'page_id':row['page_id'],'source':row['source'],'number':row['number']}).encode()).hexdigest()

def unresolved_matches(db,row,data,matches):
    """Only a documented distinct pair can bypass a LOCAL duplicate warning.

    Historical incorporation matches are never suppressed. Edits/reopening
    invalidate a decision; one subsequent approval of each same version is OK.
    """
    if not matches:return matches
    allowed=set()
    for event in db.execute("select after_json from audit where lot=? and action='resolver_duplicado_v05' order by id desc",(row['lot'],)):
        resolution=json.loads(event[0])
        if resolution.get('decision')!='Son movimientos distintos':continue
        captures=resolution.get('records',{})
        own=captures.get(str(row['id']))
        if not own:continue
        valid=True
        for rid,capture in captures.items():
            other=db.execute('select r.*,p.source,p.number from records r join pages p on p.id=r.page_id where r.id=? and p.lot=?',(int(rid),row['lot'])).fetchone()
            if not other or other['status']=='Eliminado':valid=False;break
            valid_version=other['version']==capture['version'] or (other['status']=='Aprobado' and other['version']==capture['version']+1)
            if not valid_version or duplicate_fingerprint(other,json.loads(other['data']))!=capture['fingerprint']:
                valid=False;break
        if valid and duplicate_fingerprint(row,data)==own['fingerprint']:allowed.update(int(x) for x in captures if int(x)!=row['id'])
    return [m for m in matches if not (m['Ámbito']=='Este lote' and m['ID'] in allowed and m['Tipo'] in ('Duplicado del lote','Aprobado'))]

def resolve_duplicate(db,lot,expected,actor,decision,keep,other,reason,*,confirmed=False):
    if not actor.strip() or not confirmed:raise ValueError('Identifícate y confirma la decisión sobre estos dos registros.')
    if decision not in ('Es otra copia del mismo movimiento','Son movimientos distintos','Necesito verificar'):
        raise ValueError('Selecciona una decisión documental.')
    reason=evidence_reason(reason)
    if keep==other or set(expected)!={keep,other}:raise ValueError('Identifica dos registros distintos del lote y cuál se conserva.')
    db.execute('begin immediate')
    with db:
        rows={r['id']:r for r in db.execute('select r.*,p.source,p.number,p.lot,p.digest from records r join pages p on p.id=r.page_id where p.lot=? and r.id in (?,?)',(lot,keep,other))}
        if len(rows)!=2 or any(r['version']!=expected[rid] or r['status']=='Eliminado' for rid,r in rows.items()):raise ValueError('Los registros cambiaron. Recarga la guía.')
        a,b=rows[keep],rows[other];da,dbb=json.loads(a['data']),json.loads(b['data'])
        if not store.duplicate_candidate(a,da,b,dbb):raise ValueError('Estos registros no forman una coincidencia documental detectada.')
        if decision=='Es otra copia del mismo movimiento':
            if b['status']!='Pendiente':raise ValueError('No se excluyen aprobaciones históricas. Requieren reapertura explícita.')
            store._write_record(db,b,dbb,dbb,actor,'excluir_copia_v05','Eliminado',justificación=reason,conservado=keep)
        captures={str(rid):{'version':r['version'],'fingerprint':duplicate_fingerprint(r,json.loads(r['data']))} for rid,r in rows.items()}
        return store._event(db,lot,'resolver_duplicado_v05',actor,before={'records':captures},after={'decision':decision,'kept':keep,'other':other,'other_disposition':'Excluido como copia' if decision=='Es otra copia del mismo movimiento' else 'Conservado pendiente; no se aprueba','reason':reason,'records':captures})

def save_categories(db,lot,expected,edits,actor,*,confirmed=False):
    """Only categories may cross guide boundaries; atomic, versioned, no approval."""
    if not actor.strip() or not confirmed:raise ValueError('Identifícate y confirma la tabla antes de guardar categorías.')
    if not edits or set(edits)!=set(expected):raise ValueError('Selecciona las filas que cambiarán.')
    allowed=set(category_names())|{'Por clasificar'}
    if any(value not in allowed for value in edits.values()):raise ValueError('Selecciona una categoría del catálogo activo.')
    db.execute('begin immediate')
    with db:
        view=store.review_snapshot(db,lot)
        for rid,version in expected.items():
            entry=view['entries'].get(rid)
            if not entry or entry['row']['version']!=version or entry['row']['status']!='Pendiente':raise ValueError('Cambió una fila o ya está aprobada. Recarga la tabla completa.')
        ids=[]
        for rid,category in edits.items():
            row=view['entries'][rid]['row'];old=json.loads(row['data'])
            data=store._edit_data(old,{'category':category},actor,validate_existing_amount=False)
            if data!=old:
                store._write_record(db,row,old,data,actor,'categoría_agrupada_v05','Pendiente');ids.append(rid)
        if ids:store._event(db,lot,'resumen_categorías_v05',actor,after={'records':ids,'confirmed':True,'scope':'Solo categoría; sin confirmación de cantidades, fechas o destinos'})
        return ids

def operational_summary(data,events=()):
    verified_quantity=bool(data.get('qty_confirmed_by'))
    for e in events:  # newest first; reopening or changing the amount invalidates old proof
        if e.get('action')=='reabrir':break
        after=json.loads(e.get('after_json') or '{}') or {}
        captured=after.get('data',{})
        if captured and any(captured.get(k)!=data.get(k) for k in ('signed','unit','desc','gd')):break
        if e.get('action')=='guardar' and 'PASO 4: cotejo visual' in (e.get('after_json') or ''):
            verified_quantity=True;break
    return {'Emisor':data.get('issuer_name_raw') or data.get('issuer') or 'Sin lectura',
            'Destinatario':data.get('recipient_name') or data.get('legal_recipient') or 'Sin lectura',
            'Punto de emisión':data.get('emission_center_candidate') or data.get('emission_place_raw'),
            'Origen detectado':data.get('origin_document') or data.get('origin_observation_raw')
                              or data.get('emission_center_candidate') or data.get('origin_raw') or 'Sin lectura',
            'Origen operacional':data.get('origin') or 'Por confirmar',
            'Destino documental':data.get('destination_document'),
            'Destino propuesto':data.get('dest') or 'Por confirmar',
            'Finalidad del movimiento':data.get('movement_purpose') or ('Para reparación' if 'REPARACION' in str(data.get('desc','')).upper() else data.get('direction') or 'Por confirmar'),
            'Cantidad verificada':f"{data.get('signed'):g} {data.get('unit') or ''}" if verified_quantity and isinstance(data.get('signed'),(int,float)) else None}
