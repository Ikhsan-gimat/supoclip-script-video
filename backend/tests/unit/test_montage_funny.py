import pytest
from types import SimpleNamespace
from src.montage.funny import FunnyPlan,validate_funny,plan_funny
from src.workflows.units import build_units
from src.workflows.contracts import WorkflowOptions,WorkflowSpec
from src.workflows.options import parse_workflow_request
from src.workflows.errors import WorkflowError,WorkflowRequestError
from src.workflows.planning import PlanInput
from src.workflows.llm import PlanStats

def fixture():
    idx=build_units({'words':[{'start':i*7000,'end':i*7000+5500,'text':t} for i,t in enumerate(['Я никогда не проигрываю.','Я снова проиграл.','Это была тренировка.','Что в чате?','Там смеются.','Понятно.'])]},'')
    ep={'title':'Уверенный игрок','explanation':'Уверенное обещание сменяется признанием поражения','confidence':90,'skill':'setup_payoff','beats':[{'role':role,'first_unit':i,'last_unit':i} for role,i in [('setup',1),('punchline',2),('reaction',3)]]}
    return idx,FunnyPlan(episodes=[ep])

def test_options_persist_and_separate_caches():
    spec=parse_workflow_request({'workflow_options':{'ai_montage':True,'montage_mode':'funny'}},'auto')
    assert WorkflowOptions.from_json(spec.options.to_json()).for_workflow('highlights').montage_mode=='funny'
    assert spec.fingerprint()!=WorkflowSpec('highlights',WorkflowOptions(ai_montage=True),'auto').fingerprint()
    with pytest.raises(WorkflowRequestError):
        parse_workflow_request({'workflow_options':{'montage_mode':'funny'}},'auto')

def test_boundaries_punchline_and_duplicate_episode():
    idx,p=fixture(); allowed=set(range(1,len(idx)+1))
    assert not validate_funny(p,idx,allowed,10,45)
    assert validate_funny(p,idx,allowed,10,12)
    assert validate_funny(p.model_copy(update={'episodes':p.episodes*2}),idx,allowed,10,45)
    p.episodes[0].beats[0].role='reaction'
    assert validate_funny(p,idx,allowed,10,45)

@pytest.mark.asyncio
async def test_separate_clip_and_no_forced_joke(monkeypatch):
    from src.montage import funny
    idx,p=fixture()
    async def progress(*a):pass
    ctx=SimpleNamespace(spec=WorkflowSpec('highlights',WorkflowOptions(ai_montage=True,montage_mode='funny'),'auto'),source_seconds=45,progress=progress)
    outline=SimpleNamespace(one_line='Диалог',key_topics=[],language='ru')
    inp=PlanInput(ctx=ctx,index=idx,outline=SimpleNamespace(outline=outline,mode='full'),language='ru',stats=PlanStats())
    monkeypatch.setattr(funny,'build_agent',lambda *a,**kw:object())
    async def run(*a,**kw):return p,[]
    monkeypatch.setattr(funny,'run_with_repair',run)
    segments,plan=await plan_funny(inp)
    assert len(segments)==1 and segments[0]['montage_mode']=='funny'
    assert not segments[0]['workflow_meta']['burn_hook_title']
    assert len(segments[0]['source_ranges'])==1  # Adjacent speech keeps its comic pauses.
    p.episodes=[]
    with pytest.raises(WorkflowError) as e:await plan_funny(inp)
    assert e.value.code=='no_funny_moments'
