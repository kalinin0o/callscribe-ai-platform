"""Real bounded StateGraph; existing retrieval and RAG own factual work and validation."""
import asyncio
from fastapi import HTTPException
from langgraph.graph import StateGraph, START, END
from langgraph.errors import GraphRecursionError
from langsmith.run_helpers import tracing_context
from pydantic import ValidationError
from app.infrastructure.llm import LLMProviderError
from app.infrastructure.observability import request_trace, stage
from app.modules.knowledge.rag import RAGService, build_context, signature, INSUFFICIENT_ANSWER
from app.modules.knowledge.schemas import KnowledgeSearchInput, KnowledgeSearchResponse
from .model import AgentModel
from .tools import KnowledgeTools, AgentLimitError
from .schemas import AgentState, AgentResponse, AgentError, Action, ToolCall

class BorrowedChain:
    def __init__(self,model):self.model=model
    async def answer(self,*args,**kwargs):return await self.model.answer(*args,**kwargs)
    async def close(self):pass  # The agent owns the shared Ollama transport.

class RetrievedKnowledge:
    """Feed a fenced retrieval snapshot into existing RAG, without another embedding/search."""
    def __init__(self,agent,state):self.agent,self.state=agent,state
    def __getattr__(self,name):return getattr(self.agent.service,name)
    async def search(self,workspace,owner,knowledge,data):
        await self.agent.check_sources(self.state['found_sources'])
        return KnowledgeSearchResponse(query=data.query,top_k=data.top_k,items=self.state['found_sources'])

class AgentService:
    def __init__(self,service,settings,model_factory=None,tools_factory=None):
        self.service,self.settings=service,settings
        self.model_factory=model_factory if model_factory is not None else AgentModel
        self.tools_factory=tools_factory if tools_factory is not None else KnowledgeTools
        self.history=[]

    async def check_sources(self,hits):
        sources=build_context(self.settings,self.question,hits)
        await RAGService(self.service,self.settings)._check_sources(self.workspace,self.owner,self.knowledge,sources,self.original)
        return sources

    def failure(self,code):
        return {'status':'failed','error':AgentError(code=code),'final_answer':'Не удалось выполнить запрос агента. Повторите запрос вручную.','sources':[],
            'actions':list(self.history),'retrieval_attempts':self.tools.search_calls,'execution_mode':self.mode}

    def node(self,name,function):
        async def invoke(state):
            with stage('agent_'+name,retrieval_attempts=self.tools.search_calls,model=self.settings.rag_model) as observation:
                try:
                    result=await function(state)
                    self.history.append(Action(operation=name,status='completed'))
                    return {**result,'actions':list(self.history),'retrieval_attempts':self.tools.search_calls,'execution_mode':self.mode}
                except HTTPException as exc:
                    if exc.status_code in {401,403,404}:raise
                    code='timeout' if exc.status_code==504 else 'sources_changed' if exc.status_code==409 else 'tool_error'
                except TimeoutError:code='timeout'
                except AgentLimitError:code='limit_exceeded'
                except (ValidationError,ValueError,TypeError,KeyError):code='invalid_response'
                except LLMProviderError as exc:code='timeout' if exc.code=='timeout' else 'model_error'
                except Exception:code='model_error'
                observation.update(error_type='timeout' if code=='timeout' else 'provider_error')
                self.history.append(Action(operation=name,status='failed'))
                return self.failure(code)
        return invoke

    async def route_query(self,state):
        supported=await self.model.supports_tools()
        self.mode='tool_calling' if supported else 'bounded_fallback'
        if supported:
            plan=await self.model.plan(state['original_question'],list(self.tools.tools.values()))
            mode='tool_calling'
        else:
            # Explicit deterministic fallback: no synthetic model tool_call objects/messages.
            listing=any(term in state['original_question'].lower() for term in ('список документов','какие документы','list documents'))
            plan=[ToolCall(name='list_knowledge_documents',args={})] if listing else [ToolCall(name='search_knowledge',args={'query':state['original_question'],'top_k':self.top_k})]
            mode='bounded_fallback'
            self.history.append(Action(operation='bounded_fallback',status='completed'))
        self.mode=mode
        if len(plan)>3 or len({item.name for item in plan})!=len(plan):raise AgentLimitError('Plan limit')
        for call in plan:
            if call.name=='search_knowledge':
                # Search first uses original user question. Model cannot replace intent/scope.
                call.args=KnowledgeSearchInput.model_validate(call.args).model_dump()
                call.args['query']=state['original_question'];call.args['top_k']=self.top_k
        route='documents' if any(item.name=='search_knowledge' for item in plan) else 'metadata' if plan else 'abstain'
        return {'plan':plan,'route':route,'execution_mode':mode}

    async def retrieve_documents(self,state):
        results=list(state['tool_results']);hits=[]
        for call in state['plan']:
            try:
                result=await self.tools.invoke(call.name,call.args)
            except BaseException:
                self.history.append(Action(operation=call.name,status='failed'));raise
            self.history.append(Action(operation=call.name,status='completed'))
            results.append({'name':call.name,'result':result.model_dump()})
            if call.name=='search_knowledge':hits=result.items
        return {'tool_results':results,'found_sources':hits}

    async def evaluate_context(self,state):
        if state['route']=='metadata':
            names=[]
            for item in state['tool_results']:
                result=item['result']
                names.extend(doc['filename'] for doc in result.get('items',[]))
                if 'filename' in result:names.append(result['filename'])
            answer='Документы: '+', '.join(names) if names else 'В базе знаний нет документов на выбранной странице.'
            return {'status':'succeeded','final_answer':answer,'sufficient':False}
        if not state['found_sources']:return {'sufficient':False}
        sources=await self.check_sources(state['found_sources'])
        sufficient=await self.model.evaluate(state['original_question'],sources)
        return {'sufficient':sufficient}

    async def rewrite_query(self,state):
        if self.tools.search_calls>=2:raise AgentLimitError('Search limit')
        query=await self.model.rewrite(state['original_question'],state['current_query'])
        query=KnowledgeSearchInput(query=query,top_k=self.top_k).query
        return {'current_query':query,'plan':[ToolCall(name='search_knowledge',args={'query':query,'top_k':self.top_k})]}

    async def generate_answer(self,state):
        # Reuse all RAG grounding, citation checks, generation and post-I/O fencing.
        rag=RAGService(RetrievedKnowledge(self,state),self.settings,chain_factory=lambda settings:BorrowedChain(self.model))
        result=await rag._ask(self.workspace,self.owner,self.knowledge,KnowledgeSearchInput(query=state['original_question'],top_k=self.top_k))
        return {'final_answer':result.answer,'sources':result.sources,
            'status':'insufficient_context' if result.insufficient_context else 'succeeded'}

    async def finalize(self,state):
        await self.tools.require_base()
        if state['sources']:await self.check_sources(state['found_sources'])
        if state['status']=='running':return {'status':'insufficient_context','final_answer':INSUFFICIENT_ANSWER,'sources':[]}
        return {}

    def build_graph(self):
        graph=StateGraph(AgentState)
        for name in ('route_query','retrieve_documents','evaluate_context','rewrite_query','generate_answer','finalize'):
            graph.add_node(name,self.node(name,getattr(self,name)))
        graph.add_edge(START,'route_query')
        graph.add_conditional_edges('route_query',lambda state:'finalize' if state['status']=='failed' or state['route']=='abstain' else 'retrieve_documents')
        graph.add_conditional_edges('retrieve_documents',lambda state:'finalize' if state['status']=='failed' else 'evaluate_context')
        graph.add_conditional_edges('evaluate_context',lambda state:'finalize' if state['status']!='running' else 'generate_answer' if state['sufficient'] else 'rewrite_query' if state['retrieval_attempts']<2 else 'finalize')
        graph.add_conditional_edges('rewrite_query',lambda state:'finalize' if state['status']=='failed' else 'retrieve_documents')
        graph.add_edge('generate_answer','finalize')
        graph.add_edge('finalize',END)
        return graph.compile(debug=False)  # Stateless: no checkpoint or persistent conversation memory.

    async def ask(self,workspace,owner,knowledge,data):
        self.workspace,self.owner,self.knowledge,self.question,self.top_k=workspace,owner,knowledge,data.query,data.top_k
        self.tools=self.tools_factory(self.service,workspace,owner,knowledge,self.settings)
        self.history=[]
        self.mode='unknown'
        await self.tools.require_base()  # Before capability discovery or any LLM/tool call.
        self.original={item['_id']:signature(item) for item in await self.service.repository.searchable_documents(workspace,knowledge)}
        state:AgentState={'original_question':data.query,'current_query':data.query,'actions':[], 'found_sources':[],
            'retrieval_attempts':0,'tool_results':[],'plan':[],'route':'abstain','sufficient':False,'status':'running',
            'final_answer':'','sources':[],'error':None,'execution_mode':'unknown'}
        self.model=None
        with request_trace(self.settings,kind='agent') as trace:
            trace.update(query_chars=len(data.query),top_k=data.top_k)
            try:
                async with asyncio.timeout(self.settings.agent_request_timeout_seconds):
                    self.model=self.model_factory(self.settings)
                    # Disable LangSmith even if enabled globally; never trace full graph state.
                    with tracing_context(enabled=False):
                        state=await self.build_graph().ainvoke(state,config={'recursion_limit':12,'callbacks':[]})
            except TimeoutError:state.update(self.failure('timeout'))
            except GraphRecursionError:state.update(self.failure('limit_exceeded'))
            except HTTPException:raise
            except Exception:state.update(self.failure('model_error'))
            finally:
                if self.model is not None:
                    try:
                        async with asyncio.timeout(5):await self.model.close()
                    except Exception:state.update(self.failure('model_error'))
            if state['status']=='failed':trace.update(error_type='timeout' if state['error'].code=='timeout' else 'provider_error')
            trace.update(retrieval_attempts=self.tools.search_calls,tool_calls=self.tools.calls,source_count=len(state['sources']),
                insufficient_context=state['status']!='succeeded')
        return AgentResponse(answer=state['final_answer'],sources=state['sources'],insufficient_context=state['status']!='succeeded',
            status=state['status'],execution_mode=state['execution_mode'],actions=state['actions'],
            retrieval_attempts=self.tools.search_calls,error=state['error'])
