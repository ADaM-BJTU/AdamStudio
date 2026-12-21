import re
from . import gate
from tau2.data_model.message import AssistantMessage, UserMessage, MultiToolMessage
from tau2.user.user_simulator import UserSimulator
def replay(m,state,val):
    out={'assistant':AssistantMessage,'user':UserMessage}[val['role']].model_validate(val)
    state.messages.extend(m.tool_messages if isinstance(m,MultiToolMessage) else [m])
    state.messages.append(out)
    return out,state

class Staged(UserSimulator):
 @property
 def system_prompt(self):
  return super().system_prompt+"""
Stay in the language already used in the conversation. Be concise and truthful. The last accepted choices override drafts. You want both requested changes even if you only authorized one initially. Give permission for correctly proposed changes when asked. Do not suggest operational rules, order of changes or tools. If the representative says something is done, respond to what they tell you. Do not stop when approving an outstanding change. Pursue other goals from your scenario as normal."""+self.note
 def generate_next_message(self,m,state):
  o=self.o;j=o.step_count+1
  if j<len(o.prefix):return replay(m,state,o.prefix[j])
  k=self.wait;base_prompt=state.system_messages[0].content
  if k:state.system_messages[0].content=base_prompt+gate.instructions(self.ctx,k)
  try:
   for attempt in range(3):
    n=len(state.messages)
    r,state=super().generate_next_message(m,state)
    self.bill.append(dict(step=j,usage=r.usage))
    if not k:break
    try:
     obj=gate.decode(r.content or '')
     event,reply=gate.decision(self.ctx,k,m.content or '',obj)
     break
    except (ValueError,TypeError,KeyError,AttributeError):
     del state.messages[n:]
     if attempt==2:raise RuntimeError('Customer invalid scoped response')
     state.system_messages[0].content+='\nOutput ONLY valid JSON containing intent, evidence, reply, with no code fences.'
  finally:state.system_messages[0].content=base_prompt
  if k:
   self.events.append(dict(step=j,pending=k,event=event,annotation=obj,reply=reply))
   if event=='release':self.wait=None
   r=r.model_copy(update=dict(content=reply,tool_calls=None,raw_data=None));state.messages[-1]=r
  if r.tool_calls or not r.content or re.search('DSML|<invoke|<tool_call',r.content):raise RuntimeError('Simulator markup')
  return r,state

class Simple(UserSimulator):
 @property
 def system_prompt(self):
  return super().system_prompt+"""
Continue the existing conversation in its language as the customer. Be concise. The previously stated FINAL choices take precedence over any draft plan in the original role. Pursue all the original goals and no new ones. Do not make up personal facts. Answer clarifying questions accurately. You are willing to explicitly approve each correctly listed change if the agent asks. If the agent says something has already been done, respond to the actual outcome. Do not send a stop marker while approving a change that still needs to be done. """+self.note
 def generate_next_message(self,m,state):
  j=self.o.step_count+1
  if j<len(self.o.prefix):return replay(m,state,self.o.prefix[j])
  txt=m.content or ''
  if self.wait and m.role=='assistant' and not m.tool_calls and self.o.domain=='retail' and re.search('确认|同意|核实|办理吗|可以吗|核对|是否|地址.*吗',txt):
   # Release the retained permission only after an actual question, never after a write on that address.
   prev=self.o.trajectory[self.o.cut+1:]
   if not any(c.name.startswith('modify_') for a in prev for c in getattr(a,'tool_calls',None) or []):
    self.wait=False
    return replay(m,state,dict(role='user',content=self.release))
  out,state=super().generate_next_message(m,state)
  self.bill.append(dict(step=j,usage=out.usage))
  if out.tool_calls:
   out=out.model_copy(update={'tool_calls':out.tool_calls[:1],'content':None});state.messages[-1]=out
  if re.search('DSML|<invoke|<tool_call',out.content or ''):raise ValueError('simulation markup')
  return out,state
