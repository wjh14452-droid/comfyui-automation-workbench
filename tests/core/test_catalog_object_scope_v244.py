import copy
import unittest

from backend import native
from backend.catalog_contract import COMPACT_CONTRACT, COMPACT_SCHEMA, decode_catalog, encode_catalog
from backend.catalog_gap_closure import apply, attach, targets, canonical_id, resolve_retry_id, _usable_refs
from backend.catalog_scope_evidence import constrain_catalog_updates
from backend.catalog_task_contract import check_envelope
from backend.catalog_wire_audit import conforms
from backend.missing_look import normalize_missing_looks
from backend.planning_batches import catalog_request, freeze_catalog, relationships_request
from backend.prop_ranking_input import ranking_key, _v3_ranking_key, selection_current, retain_legacy_key


def source(text='甲、乙同时出镜。'):
    return {'episode_id':'EP001','locked_version':'V1','draft':{'blocks':[
        {'id':'P000001','kind':'action','text':text}]}}


def character(ref,name):
    return {'asset_id':ref,'asset_type':'CHARACTER','name':name,'definition':{},'definition_status':'LOCKED'}


def look(ref,owner):
    return {'asset_id':ref,'asset_type':'LOOK','parent_asset_id':owner,'name':ref,'definition':{},
            'evidence':['EP001:P000001'],'definition_status':'LOCKED'}


def staging(people,hints=(),catalog=()):
    scene={'scene_id':'SC001','source_end_id':'P000001','source_paragraph_ids':['P000001'],
           'source_evidence_ids':['P000001'],'location_refs':[],
           'people':[{'person_ref':p,'presence_type':'visible','look_refs':[]} for p in people]}
    result={'episodes':{'EP001':{'scenes':[scene],'unresolved':list(hints)}}}
    return {'frozen':{'catalog':list(catalog)},'batches':[{'source_versions':{'EP001':'V1'},'relationships':result}]}


def answer(t,kind,ids):
    return {'gap_id':t['gap_id'],'outcome':kind,'asset_ids':ids,'reason':'按同段原稿核对对象和依据。',
            'evidence':[{'source_ref':'EP001:P000001'}]}


class CatalogObjectScopeTests(unittest.TestCase):
    def test_locally_created_two_missing_looks_have_independent_stable_owners(self):
        catalog=[character('CHR_A','甲'),character('CHR_B','乙')]
        st=staging(['CHR_A','CHR_B'],catalog=catalog)
        result,proof=normalize_missing_looks(st['batches'][0]['relationships'],catalog)
        self.assertEqual(len(proof),2)
        st['batches'][0]['relationships']=result
        current=targets(st,['EP001'])
        indexed={t['target_ref']:t for t in current.values()}
        self.assertEqual(set(indexed),{'CHR_A','CHR_B'})
        self.assertEqual(len(current),2)
        self.assertTrue(all(t['gap_id']==canonical_id(t) for t in current.values()))
        old_issued={k:v for k,v in indexed['CHR_A'].items() if k not in ('target_ref','target_person_ref')}
        self.assertEqual(resolve_retry_id(current,old_issued),indexed['CHR_A']['gap_id'])
        old_issued['visible_without_look']=['CHR_A','CHR_B']
        self.assertNotIn(resolve_retry_id(current,old_issued),current)
        for hint in result['episodes']['EP001']['unresolved']:hint['description']='同义改写 '+hint['target_ref']
        self.assertEqual(set(current),set(targets(st,['EP001'])))
        a,b=look('LOOK_A','CHR_A'),look('LOOK_B','CHR_B')
        assets={x['asset_id']:x for x in catalog+[a,b]}
        self.assertFalse(_usable_refs(indexed['CHR_B'],['LOOK_A'],assets))
        self.assertTrue(_usable_refs(indexed['CHR_B'],['LOOK_B'],assets))
        req={'payload':{'gap_targets':list(current.values()),'confirmed_sources':[source()]}}
        rows=[answer(indexed['CHR_A'],'added',['LOOK_A']),answer(indexed['CHR_B'],'added',['LOOK_B'])]
        delta={'new_assets':[a,b],'existing_updates':[]}
        proof=apply(req,rows,delta,list(assets.values()),st)
        self.assertEqual(set(proof['accepted_new_ids']),{'LOOK_A','LOOK_B'})
        self.assertEqual({v['target_ref'] for v in proof['decisions'].values()},{'CHR_A','CHR_B'})
        # A historical proof with no object field can identify only the exact LOOK owner.
        old=copy.deepcopy(proof['decisions'][indexed['CHR_A']['gap_id']])
        old.pop('target_ref'); old.update(gap_id='old_receipt')
        st['frozen']['catalog']=list(assets.values())
        st['catalog_gap_decisions']={'old_receipt':old}
        self.assertEqual([t['target_ref'] for t in targets(st,['EP001'],remaining=True).values()],['CHR_B'])

    def test_new_wire_identifies_each_source_object_legacy_ambiguity_not_guessed(self):
        s=source(); frozen=freeze_catalog([], [s])
        r=relationships_request(frozen,[s])
        item=r['response_format']['json_schema']['schema']['properties']['relationships']['properties']['episodes']['properties']['EP001']['properties']['unresolved']['items']
        self.assertIn('target_ref',item['required'])
        hints=[{'kind':'MISSING_CHARACTER','target_ref':name,'description':name+'缺少身份','source_evidence_ids':['P000001']} for name in ['甲','乙']]
        st=staging([],hints)
        now=targets(st,['EP001'])
        self.assertEqual(len(now),2)
        for hint in hints:hint.pop('target_ref')
        with self.assertRaisesRegex(ValueError,'区分'):targets(st,['EP001'])

    def test_ownerless_legacy_look_does_not_issue_new_paid_repair(self):
        st=staging([], [{'kind':'MISSING_LOOK','description':'旧未知衣装','source_evidence_ids':['P000001']}])
        req={'catalog_wire_contract':COMPACT_CONTRACT,'system':'','payload':{'confirmed_sources':[source()]},
             'response_format':{'json_schema':{'schema':copy.deepcopy(COMPACT_SCHEMA)}}}
        with self.assertRaisesRegex(ValueError,'没有唯一可核对的人物编号'):
            attach(req,st,['EP001'])

    def test_screen_only_target_may_be_not_required_without_existing_location(self):
        hint={'kind':'MISSING_LOCATION','target_ref':'LED屏','description':'仅屏幕内容','source_evidence_ids':['P000001']}
        st=staging([],[hint])
        t=next(iter(targets(st,['EP001']).values()))
        req={'payload':{'gap_targets':[t],'confirmed_sources':[source('LED屏只显示日期和文字。')]}}
        proof=apply(req,[answer(t,'not_required',[])],{'new_assets':[],'existing_updates':[]},[],st)
        self.assertEqual(proof['ready_scenes'],{'EP001':['SC001']})
        req['payload']['confirmed_sources']=[source('真实物理地点内有人。')]
        with self.assertRaisesRegex(ValueError,'不能以无需建资产跳过'):
            apply(req,[answer(t,'not_required',[])],{'new_assets':[],'existing_updates':[]},[],st)

    def test_catalog_continuation_issues_prior_prop_and_single_letter_person(self):
        prior=[{'asset_id':'PROP_KEY','asset_type':'PROP','name':'金色钥匙','definition_status':'LOCKED',
                'definition':{'usage_rules':{'episode_ids':['EP000']}}},
               character('CHR_J','杰'),look('LOOK_J','CHR_J')]
        prior[2]['evidence']=[]
        src=source('杰默默走进门，坐下。')
        src['draft']['blocks'] += [{'id':'P000002','kind':'dialogue','speaker':'小安','text':'看，我手上这把金色钥匙。'},
                                  {'id':'P000003','kind':'action','text':'她将它举高展示。'}]
        r=catalog_request([src],prior)
        payload=r['payload']
        self.assertEqual(set(payload['writable_existing_asset_ids']),{'PROP_KEY','CHR_J','LOOK_J'})
        self.assertEqual({a['asset_id'] for a in payload['existing_assets']},set(payload['writable_existing_asset_ids']))
        update={'asset_id':'PROP_KEY','episode_ids':['EP001'],'evidence':['EP001:P000002','EP001:P000003']}
        fixed,_=constrain_catalog_updates(r,{'new_assets':[],'existing_updates':[update]},prior,[src])
        self.assertEqual(set(fixed['existing_updates'][0]['evidence']),set(update['evidence']))

    def test_current_locked_status_nonnull_historical_still_decodes(self):
        src=source('桌上有一把钥匙。');r=catalog_request([src],[])
        schema=r['response_format']['json_schema']['schema']
        asset={'asset_id':'PROP_001','asset_type':'PROP','name':'钥匙','scope':'GLOBAL','description':'钥匙',
               'definition':{'usage_rules':{'episode_ids':['EP001']}},'evidence':['EP001:P000001'],'definition_status':None}
        wire=encode_catalog({'new_assets':[asset],'existing_updates':[]},COMPACT_CONTRACT)
        self.assertNotEqual(conforms(wire,schema,schema),'matches')
        with self.assertRaisesRegex(ValueError,'definition_status=LOCKED'):check_envelope(r,wire)
        historic,_=decode_catalog(wire,COMPACT_CONTRACT)
        self.assertIsNone(historic['new_assets'][0].get('definition_status'))
        wire['new_assets'][0]['definition_status']='LOCKED'
        self.assertEqual(conforms(wire,schema,schema),'matches')
        check_envelope(r,wire)

    def test_ranking_tracks_continuation_not_unrelated_whole_drama(self):
        prop={'asset_id':'PROP_K','asset_type':'PROP','name':'铜钥匙','definition':{}}
        eps=[{'id':'EP001','text':'第1集\n1-1 门厅 日 内\n安娜：今天真早。\n▲他拿出铜钥匙。\n▲他将它交给安娜。'},
             {'id':'EP002','text':'第2集\n（承接上集）\n▲安娜把它藏进抽屉。'},
             {'id':'EP003','text':'第3集\n▲两人吃饭。'}]
        initial=ranking_key([prop],eps)
        before=copy.deepcopy(eps);before[0]['text']=before[0]['text'].replace('今天真早','今天很早')
        before[2]['text']='第3集\n▲两人喝茶。'
        self.assertEqual(ranking_key([prop],before),initial)
        local=copy.deepcopy(eps);local[0]['text']=local[0]['text'].replace('将它交给安娜','将它折断')
        self.assertNotEqual(ranking_key([prop],local),initial)
        continued=copy.deepcopy(eps);continued[1]['text']=continued[1]['text'].replace('藏进抽屉','丢出窗外')
        self.assertNotEqual(ranking_key([prop],continued),initial)
        # A previous completed v3 key is not charged again without an edit;
        # the old inputs are migrated when a real before/after edit starts.
        p={'episodes':eps,'prop_selection':{'ranking_input_key':_v3_ranking_key([prop],eps)}}
        self.assertTrue(selection_current(p,[prop]))
        retain_legacy_key(p,[prop]);self.assertEqual(p['prop_selection']['ranking_input_key'],initial)
        p['episodes']=continued;self.assertFalse(selection_current(p,[prop]))

    def test_real_manual_edit_migrates_before_old_v3_is_reused(self):
        from backend.engine import Engine
        prop={'asset_id':'PROP_K','asset_type':'PROP','name':'铜钥匙','definition':{}}
        text='第1集\n1-1 门厅 日 内\n安娜：今天真早。\n▲他拿出铜钥匙。\n▲他将它交给安娜。'
        episodes=native.split_episodes(text)
        p={'assets':[prop],'episodes':episodes,'draft':{'text':text,'confirmed':True,'confirmed_version':'V1'},
           'prop_selection':{'ranking_input_key':_v3_ranking_key([prop],episodes)}}
        # Actual before/after editing must use previous input rather than guess the past.
        Engine.__new__(Engine)._apply_fields(p,{'draft_text':text.replace('今天真早','今天很早')})
        self.assertTrue(selection_current(p,[prop]))
        Engine.__new__(Engine)._apply_fields(p,{'draft_text':p['draft']['text'].replace('将它交给安娜','将它折断')})
        self.assertFalse(selection_current(p,[prop]))
