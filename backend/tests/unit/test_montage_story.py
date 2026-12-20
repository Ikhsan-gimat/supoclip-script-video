import pytest
from src.montage.story import StoryPlan, validate_story
from src.workflows.units import build_units
from src.workflows.contracts import WorkflowSpec, WorkflowOptions


def index():
    words=[]
    for i,text in enumerate(('Начали.','Отступление.','Получилось.','Пауза.','Победа.')):
        words.append({'start':i*10000,'end':i*10000+5000,'text':text})
    return build_units({'words':words},'')


def plan(ids=(1,3,5)):
    return StoryPlan(found=True,premise='Одна попытка и её результат',title='Победа',skill='setup_payoff',
        beats=[{'role':role,'first_unit':i,'last_unit':i,'reason':'Этап одного события'}
               for role,i in zip(('hook','climax','resolution'),ids)])


def test_selects_short_spans_across_source():
    idx=index()
    assert not validate_story(plan(),idx,10,30,set(range(1,6)))
    ranges=[idx.range_seconds(b.first_unit,b.last_unit) for b in plan().beats]
    assert ranges[0][0]<1 and ranges[-1][0]>39
    assert sum(b-a for a,b in ranges)<18


def test_rejects_invalid_story_and_budget():
    idx=index()
    assert validate_story(plan((1,5,3)),idx,10,30,set(range(1,6)))
    assert validate_story(plan((1,3,99)),idx,10,30,set(range(1,6)))
    assert validate_story(plan(),idx,1,8,set(range(1,6)))


def test_story_uses_new_cache_and_planner():
    normal=WorkflowSpec('highlights',WorkflowOptions(),'auto')
    story=WorkflowSpec('highlights',WorkflowOptions(ai_montage=True),'auto')
    assert normal.legacy and not story.legacy
    assert story.basic_highlight_controls
    assert normal.fingerprint()!=story.fingerprint()


@pytest.mark.asyncio
async def test_planner_outputs_one_story_or_explicit_error(monkeypatch):
    from types import SimpleNamespace
    from src.montage import story
    from src.workflows.errors import WorkflowError
    from src.workflows.llm import PlanStats
    from src.workflows.planning import PlanInput
    idx=index()
    outline=SimpleNamespace(one_line='Одна история',key_topics=[],language='ru',story_arcs=[],model_dump_json=lambda:'{}')
    async def progress(*args): pass
    ctx=SimpleNamespace(spec=WorkflowSpec('highlights',WorkflowOptions(ai_montage=True),'auto'),source_seconds=45,progress=progress,plan_cache=None)
    inp=PlanInput(ctx=ctx,index=idx,outline=SimpleNamespace(outline=outline,mode='full'),language='ru',stats=PlanStats())
    async def run(*args,**kwargs):
        # Three complete excerpts span the source rather than candidate highlight IDs.
        p=plan()
        return p
    monkeypatch.setattr(story,'run_cached_plan',run)
    segments,saved=await story.plan_story(inp)
    assert len(segments)==1
    assert len(segments[0]['source_ranges'])==3
    assert saved['story_version']==2
    async def no_story(*args,**kwargs):
        return plan().model_copy(update={'found':False,'beats':[]})
    monkeypatch.setattr(story,'run_cached_plan',no_story)
    with pytest.raises(WorkflowError,match='complete short story'):
        await story.plan_story(inp)


@pytest.mark.asyncio
@pytest.mark.parametrize("found", [True, False])
async def test_completed_decision_is_reused_without_paid_repair(monkeypatch, found):
    from types import SimpleNamespace
    from src.workflows import llm
    values = {}
    class Cache:
        async def load(self, key): return values.get(key)
        async def store(self, key, value): values[key] = value
    calls = []
    monkeypatch.setattr(llm, "model_name", lambda **kw: "test-model")
    def build(*args, **kwargs):
        assert kwargs["output_retries"] == 0
        return object()
    monkeypatch.setattr(llm, "build_agent", build)
    async def run(*args, **kwargs):
        calls.append(1)
        return SimpleNamespace(output=plan().model_copy(update={"found": found}))
    monkeypatch.setattr(llm, "run", run)
    async def ask(prompt):
        return await llm.run_cached_plan(StoryPlan, "rules", prompt, cache=Cache(),
                                         stats=llm.PlanStats(), stage="story")
    assert (await ask("same source and budget")).found == found
    assert (await ask("same source and budget")).found == found
    assert len(calls) == 1
    await ask("different budget")
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_cache_failure_stops_before_paid_call(monkeypatch):
    from src.workflows import llm
    from src.workflows.errors import WorkflowError
    class Cache:
        async def load(self, key): raise OSError("offline")
    monkeypatch.setattr(llm, "model_name", lambda **kw: "test-model")
    monkeypatch.setattr(llm, "build_agent", lambda *a, **k: pytest.fail("must not call provider"))
    with pytest.raises(WorkflowError, match="Saved analysis is unavailable"):
        await llm.run_cached_plan(StoryPlan, "rules", "source", cache=Cache(),
                                  stats=llm.PlanStats(), stage="story")


def test_continuous_story_and_long_complete_beat_are_allowed():
    idx = build_units({'words': [
        {'start': 0, 'end': 25000, 'text': 'Начали.'},
        {'start': 25000, 'end': 30000, 'text': 'Получилось.'},
        {'start': 30000, 'end': 35000, 'text': 'Победа.'},
    ]}, '')
    assert not validate_story(plan((1,2,3)), idx, 15, 60, {1,2,3})
