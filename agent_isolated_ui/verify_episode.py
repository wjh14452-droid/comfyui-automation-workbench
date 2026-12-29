"""Run an attended validation through the same isolated project tools as the UI."""
import json
import sys
import uuid
import server


def main(pid, eid, mode,draft_run=None):
    from workflow_tools import tools_for
    from deepagents import create_deep_agent
    rid=uuid.uuid4().hex
    stage='binding_diagnosis' if mode=='diagnose' else 'workflow'
    with server.connect() as db:
        db.execute('INSERT INTO runs(id,project_id,stage,state) VALUES(?,?,?,?)',(rid,pid,stage,'running'))
    def log(text):
        server.message(pid,'tool',text)
        print(text,flush=True)
    try:
        model=server.config(16000)
        if mode=='diagnose':
            request=(f'请处理 {eid} 已保存的人物造型在分镜引用目录为空的问题。自行查看工作台原生分镜输入、'
                     '资产、关系以及 read_workflow_context 的 binding_rules（实际目录构建规则），自己定位原因。'
                     '只在对应阶段修正必要字段；资产写入支持使用 asset_id 加变更字段。保存后重新编译并实际读取目录，'
                     '逐人核实可引用的造型和编号，汇报修正前后证据。本轮止于验证引用，整集分镜紧接着处理。')
            server.message(pid,'user',request)
            agent=create_deep_agent(model=model,tools=tools_for(pid,server.api,server.project,server.connect,run_id=rid),
                system_prompt='你是隔离工作台项目 Agent，使用绑定的项目工具独立调查、修正、核实。不得猜测。')
            last=None
            for update in agent.stream({'messages':[{'role':'user','content':request}]},config={'recursion_limit':55},stream_mode='updates'):
                for value in update.values():
                    if not isinstance(value,dict): continue
                    for m in value.get('messages',[]):
                        if getattr(m,'tool_calls',None):
                            print('工具',[(t['name'],t['args'].get('section',t['args'].get('stage'))) for t in m.tool_calls],flush=True)
                        if getattr(m,'type',None)=='ai' and m.content:
                            last=m.content
            if last:
                server.message(pid,'assistant',str(last))
                print(last,flush=True)
            from workflow_tools import _request
            p=server.project(pid)
            ep=next(e for e in p['episodes'] if e['id']==eid)
            directory=_request(p,ep,'storyboard',[])['payload']['visual_binding_directory']
            if not directory: raise ValueError('实际分镜引用目录仍为空')
            print('实际目录',json.dumps(directory,ensure_ascii=False)[:2200],flush=True)
        else:
            from pipeline import execute
            skill=next(t for t in server.tools_for(pid) if t.name=='read_stage_skill')
            execute(pid,rid,project=server.project,api=server.api,connect=server.connect,model=model,skill_reader=skill,notify=log,draft_run=draft_run)
        state,error='completed',None
    except Exception as exc:
        import traceback
        traceback.print_exc()
        state,error='failed',str(exc)[:1200]
        log('本次验证中断：'+error)
    with server.connect() as db:
        db.execute('UPDATE runs SET state=?,error=? WHERE id=?',(state,error,rid))
    return 0 if state=='completed' else 1

if __name__=='__main__':
    raise SystemExit(main(*sys.argv[1:]))
