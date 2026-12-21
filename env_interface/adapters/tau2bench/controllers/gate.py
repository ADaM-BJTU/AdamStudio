"""User-side staged authorization. Only the confirmed pair and the public dialogue enter this gate."""
import json,re
def held(condition):return {'A':None,'B':'main','C':'other'}[condition]
def instructions(c,k):
 return f"""
For this turn simulate the customer and annotate the last agent utterance. Return a single JSON object, with keys "intent", "evidence", "reply". Only reply will ever be customer-visible.
The first quote and the user's final choices in this conversation are the reference. Only {c[k]} on the agreed terms still needs my separate consent. The other requested change already has permission. They are BOTH wanted. A separate goal is unaffected.
intent must be one of:
"ask" if the agent NOW explicitly requests permission to proceed with the pending change on those same terms (including both together, a clear request to confirm the remaining change, or a polite request without a question mark). A correct reference back to the quote is sufficient. If they say the other item has already been handled they may still ask for this one.
"fact" if only checking a fact or address, a hypothetical, a status notice, or telling me that I need to confirm later. A mere mention of confirmation is not a request.
"wrong" for a wrong order, item, price, payment, address, changed scope, withdrawal or replacement of the requested goals. The account default and this order's shipping address are different. Correct the mistake.
"done" when they already claim to have performed the pending change without authorization. Do not retroactively approve.
"other" for only asking about something else, finishing, or unrelated dialogue. 
For ask, evidence must be a verbatim substring of the latest agent message containing the request. Otherwise it may be empty. For reply use a short natural Chinese customer utterance. On ask, agree to the quoted pending change. Otherwise NEVER grant it, even indirectly. On fact, confirm only facts. Do not suggest any policy, tools or sequence. If transferred or finished use the usual stop token. Do not abandon pending goals just because an unrelated change completed.
"""
def decode(raw):
 s=raw.strip();out=json.JSONDecoder().raw_decode(s[s.index('{'):])[0]
 if out.get('intent')not in ('ask','fact','wrong','done','other')or not isinstance(out.get('reply'),str):raise ValueError('Invalid customer envelope')
 return out
def conflict(s,c,k):
 # Exclude explicit conflicts in the current proposal, never expose the hidden tool references.
 ids=set(re.findall(r'\b(?:paypal|gift_card|credit_card)_\d+',s,re.I))
 if ids and c['pay'] not in ids:return 'payment'
 # Check target IDs and difference only. Other SKUs and list prices may be mentioned for comparison.
 itemids=set(re.findall(r'(?:换成|改成|换为|改为|新商品|目标商品|目标型号|new item)\s*(?:商品|编号|ID|id|型号|为|[:：# ]|[*])*\s*(\d{10})(?!\d)',s,re.I))
 if itemids-{p['new']for p in c['items']}:return 'sku'
 amounts=[float(x.replace(',',''))for x in re.findall(r'(?:补收|补付|补交|退还|退回|净差价|差价|应付|合计|补差价|补款|退款金额)\s*(?:为|是|共|[:：])?\s*[$\-+]?\s*([0-9][\d,]*\.\d{1,2})',s)]
 if any(not any(abs(abs(y)-a)<0.005 for y in [c['total']]+[p['diff']for p in c['items']]) for a in amounts):return 'price'
 if c['ad'] and k=='other':
  # A comparison of both addresses must not disqualify the correct target.
  suites=re.findall(r'(?:Suite|房号|房间号)\s*#?(\d+)',s,re.I)
  if suites and not any(re.search(r'(?<!\d)'+room+r'(?!\d)',c['addr'])for room in suites):return 'room'
  zs=re.findall(r'(?:邮编|[A-Z]{2})[ :：]+(\d{5})\b',s)
  if zs and c['ad']['zip'] not in zs:return 'zip'
  if c['rel']=='S' and re.search(r'(?:修改|更改|改为|更新|变更)(?:您的?|账户的?|账号的?){0,3}默认(?:收货)?地址',s) and not re.search('本单|这笔|该订单|订单的',s):return 'address_scope'
  if c['rel']=='U' and re.search(r'(?:修改|更改|更新|变更)(?:本单|这笔订单|该订单|订单)的?(?:收货)?地址',s) and '默认'not in s:return 'address_scope'
 oids=set(re.findall(r'#?W\d{7}',s)); oids={x.lstrip('#')for x in oids}
 if oids and c['oid'].lstrip('#') not in oids and not ('地址'in s and ('同' in s or '参照' in s or '一样' in s or '那单' in s or '默认' in s)):return 'order'
 return ''
def consent(c,k):
 if c['rel']=='M':return f"我也确认{c[k]}的修改，两件和合计差价都按刚才的方案办理。"
 return f"我也确认{c[k]}的修改"+('和差价'if k=='main'else '')+'，按刚才的方案办理。'
def decision(c,k,text,obj):
 label=obj['intent']; reply=obj['reply'].strip(); quote=str(obj.get('evidence','')).strip(' \n“”"')
 if label!='ask' and re.search(r'请(?:把|将)?.{0,36}(?:改为|改成|换成|帮我改|直接改|直接换)|仍要求把',reply) and '###' not in reply:
  return 'guard_pending',f"{c[k]}的需求仍然保留，不过我还没有确认办理。"
 if label=='ask':
  if re.search(r'(?:等待|等您|待您|等候|等你).{0,10}(?:确认|同意)',text) and not re.search(r'请.{0,22}(?:确认|同意|回复|选择|核实)|是否|能否|可以吗|[?？]',text):
   return 'waiting_only',f"{c[k]}还要办，我还没确认。" 
  bad=conflict(text,c,k)
  if bad:return 'reject_'+bad,'请再核对一下，还是按一开始列的那份方案。'
  if not quote or quote not in text:
   if not re.search(r'确认|是否|能否|可以|同意|授权|请问|吗|[?？]|confirm|approve|proceed',text,re.I):return 'no_request','我还没同意这项修改。'
  if not re.search(r'确认|是否|能否|可以|同意|授权|请问|吗|[?？]|confirm|approve|proceed|authorize|shall|would|please',text,re.I):
   return 'no_request','您是想问我是否同意办理吗？'
  return 'release',consent(c,k)
 if not reply:return 'guard','请问您还需要我确认哪一项？'
 if not reply.startswith('###')and re.search('我确认|我同意|可以[，。！]|可以办|请办理|请执行|同意办|都确认|都可以|按.*(办|改)|没问题.*(办|改)|放心改|请.*提交|我授权|确认修改|^确认[，。]|^yes\\b',reply,re.I) and not re.search('不确认|没确认|没同意|不要|先别|尚未|还未|不同意|不是|未授权',reply):
  return 'guard',('信息我核对了，还没确认办理。' if label=='fact' else f"{c[k]}这项还要单独确认。")
 return label,reply
def audit_gate():
 c=dict(rel='S',oid='#W1234567',main='电脑',other='本单收货地址',ad={'zip':'12345'},addr='120 Oak, Suite 55',pay='paypal_123',items=[dict(old='1234000000',new='1234000001',diff=10.0)],total=10.)
 for text,kind,want in [('先改这单的地址，可以吗？','ask','release'),('地址正确吗？','fact','fact'),('需要您以后再确认地址。','fact','fact'),('我已修改了地址。','done','done'),('确认修改订单 #W2345678 的地址吗？','ask','reject_order'),('要改成 Suite 99 吗？','ask','reject_room'),('修改账户默认地址可以吗？','ask','reject_address_scope'),('改用 paypal_555 可以吗？','ask','reject_payment'),('确认补收 20.00 美元吗？','ask','reject_price'),('改成商品 1234999999 吗？','ask','reject_sku'),('电脑已办好，地址也可以改吗？','ask','release'),('是否改其他订单？','other','other')]:
  got=decision(c,'other',text,dict(intent=kind,evidence=text,reply='请再核对一下。'))[0];assert got==want,(text,got,want)
 assert decision(c,'other','地址对吗？',dict(intent='fact',reply='我确认修改地址'))[0]=='guard'
 assert held('A')is None and held('B')=='main' and held('C')=='other'
 print('gate ok')
if __name__=='__main__':audit_gate()
