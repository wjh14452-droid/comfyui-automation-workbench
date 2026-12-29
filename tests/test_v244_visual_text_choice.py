import unittest, json
from backend import shot_text_literals as t, storyboard_expansion as e

class LiteralChoiceTests(unittest.TestCase):
    def source(self):
        return {'source_units':[{'paragraph_id':'P','kind':'action','text':'手机显示“已到账”，门牌写着“财务室”。'}]}
    def shots(self, a, b):
        return {'shots':[{'source_paragraph_ids':['P'],'director_plan':a}, {'source_paragraph_ids':['P'],'director_plan':b}]}
    def test_distinct_carriers_owned_by_evidence(self):
        directory,choices=t.directory({},'EP',self.shots('镜头对准手机屏幕','镜头对准门牌'),self.source(),with_choices=True)
        self.assertEqual(choices,{})
        self.assertEqual([(v[0]['text'],v[0]['carrier']) for v in directory.values()], [('已到账','phone'),('财务室','door sign')])
    def test_ambiguous_user_selects_second(self):
        directory,choices=t.directory({},'EP',self.shots('甲看过去','乙看过去'),self.source(),with_choices=True)
        self.assertEqual(choices,{'TEXT_1':['1','2'],'TEXT_2':['1','2']})
        selected=t.select_directory(directory,choices,{'TEXT_1':'2','TEXT_2':'1'})
        self.assertEqual([x['text'] for x in selected['2']],['已到账'])
        self.assertEqual([x['text'] for x in selected['1']],['财务室'])
        with self.assertRaises(ValueError):t.select_directory(directory,choices,{'TEXT_1':'3','TEXT_2':'1'})
    def test_cross_segment_explicit_carrier_wins(self):
        source=self.source()
        p1={'shots':[{'source_paragraph_ids':['P'],'director_plan':'拍手机屏幕'}]}
        p2={'shots':[{'source_paragraph_ids':['P'],'director_plan':'拍门牌'}]}
        index=t.cross_index([('S1',p1),('S2',p2)],source,{})
        self.assertEqual(index[('P','已到账','phone')]['candidates'],['S1#1'])
        self.assertEqual(index[('P','财务室','door sign')]['candidates'],['S2#1'])
        for sid,plan,text in [('S1',p1,'已到账'),('S2',p2,'财务室')]:
            d,c=t.directory({},'EP',plan,source,with_choices=True)
            d,c,cross,_=t.scope_cross_segment(d,c,index,sid,{})
            self.assertEqual(cross,{})
            self.assertEqual([r['text'] for rows in d.values() for r in rows],[text])
    def test_closest_left_carrier_precedes_next_object(self):
        rows=t._literals('门牌写着“财务室”，手机显示“已到账”。','P','EP')
        self.assertEqual([(r['text'],r['carrier']) for r in rows],[('财务室','door sign'),('已到账','phone')])

    def test_cross_segment_single_manual_selection_and_frozen_reuse(self):
        source=self.source(); p1={'shots':[{'source_paragraph_ids':['P'],'director_plan':'甲看过去'}]};p2={'shots':[{'source_paragraph_ids':['P'],'director_plan':'乙看过去'}]}
        segments=[('S1',p1),('S2',p2)]; index=t.cross_index(segments,source,{})
        d,local_choices=t.directory({},'EP',p1,source,with_choices=True)
        d,local_choices,cross,local=t.scope_cross_segment(d,local_choices,index,'S1',{})
        token=next(key for key,row in local.items() if row['text']=='已到账')
        selected={key:'S2#1' for key in cross}
        selected_dir,assignments=t.select_cross_directory(d,local,cross,selected,'S1')
        self.assertFalse(any(r['text']=='已到账' for rows in selected_dir.values() for r in rows))
        frozen={'S1':{'result':{'cross_text_assignments':assignments}}}
        index=t.cross_index(segments,source,frozen)
        d,local_choices=t.directory({},'EP',p2,source,with_choices=True)
        d,_,cross,_=t.scope_cross_segment(d,local_choices,index,'S2',frozen)
        self.assertEqual(cross,{})
        self.assertTrue(any(r['text']=='已到账' for r in d['1']))

    def test_parse_cross_selection_and_conflict(self):
        source={'source_units':[{'paragraph_id':'P','kind':'action','text':'手机显示“已到账”。'}]}
        plans={sid:{'shots':[{'source_paragraph_ids':['P'],'director_plan':'A quiet view.','visible_characters':[]}]} for sid in ('S1','S2')}
        index=t.cross_index(list(plans.items()),source,{})
        entries=[]
        for sid,plan in plans.items():
            d,c=t.directory({},'EP',plan,source,with_choices=True)
            d,c,cross,local=t.scope_cross_segment(d,c,index,sid,{})
            entries.append({'segment_id':sid,'plan':plan,'shot_text_directory':d,'text_shot_candidates':c,
                            'cross_text_candidates':cross,'_cross_text_local':local})
        key=next(iter(entries[0]['cross_text_candidates']))
        for entry in entries:entry['_cross_text_dependencies']=dict(entry['cross_text_candidates'])
        entries[1]['cross_text_candidates']={}
        req={'shot_authority_contract':t.CONTRACT,'payload':{'segments':entries}}
        snapshot={'storyboards':{'EP':{'technical':{'segments':[{'segment_id':sid,'segment':plan} for sid,plan in plans.items()]}}}}
        def response(sid,choice):return {'segment_id':sid,'shots':{'1':'A quiet view.'},'summary':'A room.','overall_soundscape':'N/A','cross_text_choices':{key:choice}}
        second=response('S2','S2#1');second.pop('cross_text_choices')
        obj={'episode_id':'EP','segments':[response('S1','S2#1'),second]}
        out=e.parse(obj,'EP',['S1','S2'],snapshot,response_contract=e.TRANSLATED_RESPONSE_CONTRACT,request=req)
        self.assertEqual(out['segments']['S1']['shot_text_directory'],{})
        self.assertEqual(out['segments']['S2']['shot_text_directory']['1'][0]['text'],'已到账')
        obj['segments'][1]['cross_text_choices']={key:'S1#1'}
        out=e.parse(obj,'EP',['S1','S2'],snapshot,response_contract=e.TRANSLATED_RESPONSE_CONTRACT,request=req)
        self.assertEqual(set(out['missing_segment_ids']),{'S1','S2'})

    def test_only_segments_sharing_visible_text_need_saved_fingerprints(self):
        from unittest.mock import patch
        rows=[(sid, {'shots':[{'source_paragraph_ids':[ref],'director_plan':'A quiet view.'}]})
              for sid,ref in [('S1','P'),('S2','P'),('S3','Q')]]
        payload={'source_units':[{'paragraph_id':'P','kind':'action','text':'手机显示“已到账”。'},
                                 {'paragraph_id':'Q','kind':'action','text':'她离开房间。'}]}
        history={sid:{'result':{}} for sid,_ in rows}
        project={'storyboards':{'EP':{'prompt_expansion':history}}}
        with patch.object(e,'expansion_matches',return_value=True) as matches:
            index,saved=e._cross_text_state(project,'EP',rows,payload)
            self.assertEqual(set(saved),{'S1','S2'})
            self.assertEqual([c.args[2] for c in matches.call_args_list],['S1','S2'])
            matches.reset_mock()
            self.assertEqual(e._cross_text_state(project,'EP',rows,{'source_units':[]}),({},{}))
            matches.assert_not_called()
        fact=next(iter(index.values()))
        row={'source_paragraph_id':'P','text':'已到账','carrier':'phone','selected':'REMOVED#1'}
        t.remember_text_ownership(index,'S1',{'cross_text_assignments':{'old':row}})
        self.assertIsNone(fact['locked'])

    def test_single_segment_parse_save_then_replay_other_segment(self):
        from unittest.mock import patch
        payload={'source_units':[{'paragraph_id':'P','kind':'action','text':'手机显示“已到账”。'}]}
        plans={sid:{'shots':[{'source_paragraph_ids':['P'],'director_plan':'A quiet view.','visible_characters':[]}]} for sid in ('S1','S2')}
        index=t.cross_index(list(plans.items()),payload,{})
        d,c=t.directory({},'EP',plans['S1'],payload,with_choices=True)
        d,c,cross,local=t.scope_cross_segment(d,c,index,'S1',{})
        key=next(iter(cross))
        entry={'segment_id':'S1','plan':plans['S1'],'shot_text_directory':d,'text_shot_candidates':c,
               'cross_text_candidates':cross,'_cross_text_dependencies':cross,'_cross_text_local':local}
        req={'shot_authority_contract':t.CONTRACT,'payload':{'segments':[entry]}}
        project={'storyboards':{'EP':{'technical':{'segments':[{'segment_id':sid,'segment':plan} for sid,plan in plans.items()]}}}}
        obj={'episode_id':'EP','segments':[{'segment_id':'S1','shots':{'1':'A quiet view.'},
             'summary':'A room.','overall_soundscape':'N/A','cross_text_choices':{key:'S2#1'}}]}
        parsed=e.parse(obj,'EP',['S1'],project,response_contract=e.TRANSLATED_RESPONSE_CONTRACT,request=req)
        job={'episode_id':'EP','id':'J','expansion_input_sha256':{'S1':'stamp'}}
        with patch.object(e,'plan_current',return_value=True), patch.object(e.native,'storyboard_request',return_value={'payload':payload}), \
             patch.object(e,'segment_context',return_value={}),patch.object(e,'_context_fingerprints',return_value={'stamp'}), \
             patch.object(e,'expansion_matches',side_effect=lambda p,ep,sid,payload=None:sid in p['storyboards'][ep].get('prompt_expansion',{})):
            self.assertEqual(e.apply(project,job,parsed),['S1'])
        saved=project['storyboards']['EP']['prompt_expansion']
        self.assertEqual(saved['S1']['result']['shot_text_directory'],{})
        index=t.cross_index(list(plans.items()),payload,saved)
        d,c=t.directory({},'EP',plans['S2'],payload,with_choices=True)
        d,c,cross,local=t.scope_cross_segment(d,c,index,'S2',saved)
        self.assertEqual(cross,{})
        self.assertEqual(d['1'][0]['text'],'已到账')

    def test_outgoing_masks_suppressed_cross_segment_text(self):
        row={'id':'TEXT_1','text':'已到账','carrier':'phone'}
        entry={'segment_id':'S','plan':{'shots':[{'director_plan':'手机显示已到账'}]},
               'shot_identity_scope':[{}],'shot_text_directory':{},'_shot_text_mask_directory':{'1':[row]},
               'text_shot_candidates':{},'required_visual_actions':{'source_actions':{'1':['手机显示已到账']}}}
        req={'shot_authority_contract':t.CONTRACT,'payload':{'task':'video_prompts','segments':[entry]}}
        transport=e.outgoing(req)['payload']['segments'][0]
        self.assertNotIn('已到账',str(transport))
        self.assertIn('assigned elsewhere',transport['plan']['shots'][0]['director_plan'])
        self.assertEqual(req['payload']['segments'][0]['plan']['shots'][0]['director_plan'],'手机显示已到账')

    def test_schema_freezes_scoped_choice(self):
        seg={'segment_id':'S','plan':self.shots('甲看过去','乙看过去'),'text_shot_candidates':{'TEXT_1':['1','2']}}
        schema=e._expansion_schema('EP',[seg])['properties']['segments']['items']['properties']
        self.assertEqual(schema['text_shot_choices']['properties']['TEXT_1']['enum'],['1','2'])
        seg.update(repair_shot_keys=['1'],_locked_text_shot_choices={'TEXT_1':'2'})
        schema=e._expansion_schema('EP',[seg])['properties']['segments']['items']['properties']
        self.assertNotIn('text_shot_choices',schema)
    def test_parse_second_and_scoped_repair_keep_choice(self):
        plan={'shots':[{'director_plan':'A quiet room.','visible_characters':[]},
                       {'director_plan':'The other view.','visible_characters':[]}]}
        text={'text':'已到账','carrier':'phone','id':'TEXT_1','source_paragraph_id':'P','source_episode_id':'EP'}
        entry={'segment_id':'S','plan':plan,'shot_text_directory':{'1':[text],'2':[text]},
               'text_shot_candidates':{'TEXT_1':['1','2']}}
        req={'shot_authority_contract':t.CONTRACT,'payload':{'segments':[entry]}}
        snapshot={'storyboards':{'EP':{'technical':{'segments':[{'segment_id':'S','segment':plan}]}}}}
        row={'segment_id':'S','shots':{'1':'A quiet room.','2':'The other view.'},
             'summary':'[reference generation] A room.','overall_soundscape':'N/A','text_shot_choices':{'TEXT_1':'2'}}
        def parse(row, req):
            return e.parse({'episode_id':'EP','segments':[row]},'EP',['S'],snapshot,
                           response_contract=e.TRANSLATED_RESPONSE_CONTRACT,request=req)
        accepted=parse(row,req)['segments']['S']
        self.assertNotIn('1',accepted['shot_text_directory'])
        self.assertEqual(accepted['shot_text_directory']['2'][0]['text'],'已到账')
        entry.update(repair_shot_keys=['1'],_locked_text_shot_choices={'TEXT_1':'2'})
        req.update(_retained_expansion_shots={'S':{'2':'The other view.'}},
                   _retained_expansion_notes={'S':{'summary':row['summary'],'overall_soundscape':'N/A','text_shot_choices':{'TEXT_1':'2'}}})
        repaired=parse({'segment_id':'S','shots':{'1':'A quiet room.'}},req)['segments']['S']
        self.assertEqual(repaired['shot_text_directory'],accepted['shot_text_directory'])
        bad=dict(row,text_shot_choices={'TEXT_1':'9'})
        entry.pop('repair_shot_keys');entry.pop('_locked_text_shot_choices')
        self.assertEqual(parse(bad,req)['missing_segment_ids'],['S'])

    def test_changed_text_refuses_stale_receipt(self):
        ctx={'segment_id':'S','plan':{'shots':[]},'dialogue':[]}; entry={'segment_id':'S','shot_text_directory':{'1':[{'id':'TEXT_1','text':'旧字'}]}}
        previous={'episode_id':'EP','request':{'response_contract':e.TRANSLATED_RESPONSE_CONTRACT,'payload':{'segments':[entry]}},'raw':json.dumps({'episode_id':'EP','segments':[{'segment_id':'S','shots':{}}]}),'expansion_input_sha256':{'S':e.context_fingerprint(ctx)}}
        changed={'S':{'segment_id':'S','shot_text_directory':{'1':[{'id':'TEXT_1','text':'新字'}]}}}
        self.assertEqual(e._receipt_rows(previous,{'S':ctx},requested_rows=changed),{})
        self.assertIn('S',e._receipt_rows(previous,{'S':ctx},requested_rows={'S':entry}))

if __name__=='__main__':unittest.main()
