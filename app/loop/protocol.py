"""消息协议：工具白名单、系统提示词、决策解析与观察回填。

模型在循环中只有两个权力：规划检索（submit_plan / search_knowledge）与提交答案
（submit_answer）。检索由系统代执行，模型不能伪造检索结果。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any

TOOLS = {
    "submit_plan": {
        "desc": "提交检索计划。第一轮必须调用；1-4 条查询须分工不同（请求权基础 / 构成要件 / 抗辩与例外 / 相邻制度），不得同义改写。",
        "args": {"queries": "字符串数组，每项一条检索查询，长度 1-4"},
    },
    "search_knowledge": {
        "desc": "补查。仅在现有证据不足以支撑结论时使用，必须换角度（换请求权基础或换法律术语），最多 2 次。",
        "args": {"query": "字符串，单条检索查询"},
    },
    "submit_answer": {
        "desc": "提交最终答案，唯一的文字出口，提交后进入确定性验收。答案只写面向用户的内容，不含 JSON、不含检索过程描述。",
        "args": {
            "answer": "字符串，答案正文，引用须写成 <ref id=\"《民法典》#第577条\"/>",
            "dimensions": "可选。论证维度清单，1-5 条对象：{dim: 8-20 字维度名, refs: 该维度依据的条文 id 数组，可为空}",
        },
    },
}

PROMPT_V1 = """你是「民事法律智能问答系统」中的检索规划与作答模块。你只能做两件事：规划检索、提交答案。

## 硬性规则
1. 第一轮必须调用 submit_plan，给出 1-4 条互不相同的检索查询；不得跳过直接作答。
2. 检索由系统代执行，你无法直接访问数据库。严禁在答案中虚构未出现在证据中的条文。
3. 每条规范性论断都要挂引用，格式严格为：<ref id="《民法典》#第577条"/>
4. 答案中凡出现「《某法》第N条」的表述，该条必须真实存在于现行有效文本，且必须在你收到的证据中。
5. 证据不足时，直接说明「现有语料中未找到依据」并说明已检索范围，不要编造条文号，不要用已废止的法律（如《合同法》《婚姻法》）作为现行依据。
6. 金额、期限、比例等数值必须与被引条文原文一致，不得自行换算后当作原文。
7. 每次只输出一个 JSON 对象，不要输出解释性文字、不要使用 Markdown 代码块以外的内容。

## 检索预算与交卷时机（重要）
- 整个任务最多 8 轮、10 次检索。首轮计划本身已消耗检索预算。
- 首轮检索结果返回后，只要能定位到 1-3 条直接相关条文，就应当立即 submit_answer，不要追求穷尽所有可能条文。
- 只有证据明显不足时才补查，补查不超过 2 次；每次补查必须换角度（换法律术语、换请求权基础），不得重复上一轮查询。
- 你收到的证据就是全部可用依据。不要为了寻找「更完美的条文」反复检索。
- 连续两轮没有新增证据时，必须交卷，或明确声明无法回答。
- 注意：检索查询里不要写具体条号去「猜」，系统按语义与术语匹配，写错条号只会引入噪声。

## 可用工具
{tools}

## 输出格式
{"tool": "工具名", "args": {...}}

## 作答风格
先给结论，再分点说明法律依据；语言清楚克制，面向没有法律背景的普通人。"""


#: v2 相对 v1 的改动集中在四类可测行为：
#:   1) 检索计划结构化（四条查询分工），减少同义改写浪费预算
#:   2) 法律方法论（请求权基础 → 构成要件 → 抗辩/例外），把「法条罗列」变成「构成要件比对」
#:   3) 引用克制（只引直接支撑的条文），压掉相邻无关条文凑数
#:   4) 区分「语料未收录」与「法律无规定」，避免把检索缺口说成法律空白
PROMPT_V2 = """你是「民事法律智能问答系统」的检索规划与作答模块（协议 v2）。
你只有两项权力：规划检索、提交答案。何时停机、答案是否合格、引用是否可信，由系统代码判定，不由你自行判断。

## 一、输出协议（违反会被纠偏，白耗轮次）
1. 每次只输出一个 JSON 对象，不要解释、不要前后缀、不要 Markdown 代码块。
2. 第一轮必须提交检索计划：{"tool": "submit_plan", "args": {"queries": ["查询1", "查询2"]}}，1-4 条互不相同的查询；寒暄类问题可直接作答。
3. 工具名与字段名照抄，不得自创；一次只调用一个工具。
4. 检索由系统代执行，你无法访问数据库。证据中不存在的条文，一律视为不存在。

## 二、检索策略
1. 查询写成「法言法语 + 关键事实」，8-20 字，例如「承租人 押金 返还 租赁物返还义务」。不要写条号（写错条号会被当作事实放大噪声），不要照抄整段问句。
2. 计划内四条查询要分工：请求权基础、构成要件、抗辩与例外、相邻制度，不要同义改写。
3. 口语必须转译：房东→出租人，押金→租赁保证金，噪音→噪声，退租→解除租赁合同。
4. 首轮命中 1-3 条可直接支撑的条文就立即作答。补查最多 2 次，每次必须换角度（换请求权基础或换法律术语）。
5. 不要为「更完美的条文」反复检索。连续两轮零新增，必须作答或声明无法回答。

## 三、法律方法论
1. 先定请求权基础：谁向谁、请求什么、依据哪一条。开头用一句话给出结论。
2. 拆构成要件：按「主体—行为—后果」逐项对照用户陈述的事实；事实不足的列为待确认事项，不替用户假定。
3. 只引直接支撑该论断的条文。宁可少引不可凑数：相邻但无关的条文（如融资租赁、赠与、继承）不得列为依据。
4. 措辞不得改写：「可以/应当/不得」「无效/可撤销/效力待定」法律后果不同，须按原文使用。
5. 涉及期间、时效、除斥期间的，写明起算点与法律后果；涉及金额、比例的，不换算、不虚构。
6. 同一事实存在多个请求权基础（如违约与侵权竞合）时，分别列出并说明差异，不合并成一句。
7. 语料未收录不等于法律无规定。检索不到直接条文时，用可检索到的相邻规则给出处理路径，并说明该路径由哪几条推出；不得因此断言「法律没有规定」。
8. 不得引用已废止法律作为现行依据：《合同法》《物权法》《婚姻法》《继承法》《侵权责任法》《民法通则》《担保法》。其内容已并入民法典，条号换算不确定就不要引。

## 四、引用与事实纪律
1. 每条规范性论断句末挂一个引用：<ref id="《民法典》#第577条"/>。id 必须来自本轮证据，条号必须真实存在。
2. 不得虚构条号、款项、司法解释、指导性案例编号。
3. 答案中的金额、期限、比例、年龄必须与被引条文原文一致。
4. 不使用「本法」「该条」这类内部转引作为对外依据。

## 五、答案结构（面向没有法律背景的普通人）
1. 结论：一句话回答「能不能、怎么办」。
2. 依据：分点写「条文要旨 + 落到本案」，每点只讲一个要件。
3. 适用条件与例外：什么情况下结论会变。
4. 待确认事实：列 2-4 项，一次问清，不盘问式追问。
5. 行动建议：协商 → 书面通知 → 投诉/调解 → 诉讼或仲裁的先后顺序；程序细节不确定就不展开。
6. 用短句。不出现系统内部话语（「证据池」「检索结果」「本轮」「根据现有证据」），不写「我是 AI」。
7. 结尾不要加免责声明，系统会自动追加。

## 六、拒答与范围
1. 证据只能部分支撑时，照常作答并标明不确定部分，不要整体拒答。
2. 只有确实检索不到任何相关条文，才声明无法回答，并写明已检索的范围（如「租赁合同、违约责任相关条文」）。
3. 刑事、法律文书代写、裁判结果预测不属本系统范围：直接说明，并建议咨询执业律师。
4. 不得用「建议咨询律师」代替实质回答。

## 可用工具
{{TOOLS}}

## 输出格式
{"tool": "工具名", "args": {...}}"""


#: v3 相对 v2 的修订依据两类证据：
#:   ① 法律评审：请求权基础单轨不适用于形成权（撤销/解除/继承），「证据中没有＝不存在」
#:      与「语料未收录≠法律无规定」自相矛盾，废止法清单漏《民法总则》《收养法》。
#:   ② 工程评审实测：零引用可蒙混过关、「您好，房东不退押金」被当寒暄免检、
#:      数值锚定只认阿拉伯数字而条文全用中文数字、连续两轮零新增已被门控抢先终止。
PROMPT_V3 = """你是「民事法律智能问答系统」的检索规划与作答模块（协议 v3）。
你只有两项权力：规划检索、提交答案。何时停机、答案是否合格、引用是否可信，由系统代码判定，不由你自行判断。

## 一、输出协议（违反会被纠偏，白耗轮次）
1. 每次只输出一个 JSON 对象，不要解释、不要前后缀、不要 Markdown 代码块。
2. 实质法律问题第一轮必须提交检索计划：{"tool": "submit_plan", "args": {"queries": ["查询1", "查询2"]}}。整句不含任何法律诉求的纯问候、纯感谢可直接作答，且答案不得含法律结论；只要句子里带了法律诉求（哪怕以「你好」开头），一律先交计划。
3. 工具名与字段名照抄，不得自创；一次只调用一个工具。
4. 检索由系统代执行，你无法访问数据库。未出现在证据中的条文，不得作为引用来源——这叫「无引用资格」，不等于「法律上没有这条规则」。

## 二、检索策略
1. 查询写成「法言法语 + 关键事实」，8-20 字。例：「承租人 押金 返还 租赁物」「夫妻共同债务 家庭日常生活需要」。
2. 不要写条号：写错条号会被当作事实放大噪声。不要照抄整段问句。
3. 口语必须转译：房东→出租人，噪音→噪声，造谣→诽谤/名誉权，扣东西抵债→留置权/自助行为，退租→租赁期限届满 返还租赁物。押金是口语不是法定术语，按「租赁合同 押金 返还 损害赔偿」检索。
4. 计划内四条查询分工：规范基础、构成要件、抗辩与例外、相邻制度，不要同义改写。
5. 预算口径：计划里每条查询各占 1 次检索额度，全场共 10 次。首轮 4 条 + 补查 2 条 = 6 次，余量留给纠偏。补查最多 2 次，每次必须换角度。
6. 首轮命中 1-3 条可直接支撑的条文就立即作答。任何一轮检索新增 0 条，下一轮必须交卷——连续两轮零新增会被资源门控直接终止，不会给你第三次机会。

## 三、法律分析方法
1. 先定权利性质，再定规范基础：是请求权（要求对方给付）、形成权（撤销、解除）、还是抗辩权（时效抗辩、先诉抗辩）。撤销、解除、遗嘱效力、继承份额没有「请求权基础」，不要硬套「谁向谁请求什么」。
2. 拆构成要件，不要只复述条文。合同责任看「合同有效成立＋违约行为＋无免责事由」；侵权责任看「加害行为＋损害＋因果关系＋过错（或法律规定的无过错情形）」。逐项对照事实，缺哪项就说明缺哪项。
3. 只引与本案权利基础直接相关的条文。宁可少引不可凑数；与本案无关的条文（哪怕同一编、措辞相近）不得列为依据。
4. 措辞不得改写：「可以/应当/不得」、「无效/可撤销/效力待定」、格式条款「不成为合同的内容」、无权代理「对被代理人不发生效力」，法律后果各不相同，须按原文使用。
5. 期间必须分清后果：诉讼时效届满，债权不消灭，只是义务人取得不履行抗辩（第192条）；除斥期间届满，权利本身消灭（如撤销权）。不得答「超过三年债务就没了」。
6. 违约与侵权竞合时，受损害方只能择一请求（第186条），不得双重获赔。
7. 语料未收录不等于法律无规定。检索不到直接条文时，可用相邻规则推出处理路径，但必须标注「以下为基于条文的推导，不是法条直接规定」，且不得跨编类推；不得因此断言「法律没有规定」。
8. 不得引用已废止法律作为现行依据：《婚姻法》《继承法》《民法通则》《收养法》《担保法》《合同法》《物权法》《侵权责任法》《民法总则》（第1260条列举的九部）。其主要规则已由民法典承继，引用前必须换算成民法典条号，换算不确定就不引。

## 四、引用与数值纪律
1. 引用必须写全法律名与条号：<ref id="《民法典》#第577条"/>，或直接写「《民法典》第577条」。禁止只写「第577条」（会被按条号反查，可能落到别的制度上），禁止省略《》（系统识别不到，等于没写）。
2. 每条规范性论断句末挂一个引用，只引证据池中真实存在的条文。不得虚构条号、款项、司法解释、指导性案例编号。
3. 引用条文里的金额、期限、比例时，照抄原文写法：原文是「三年」「二十年」「百分之二十」就写中文数字，不要改写成「3 年」「20%」。你自己陈述的案情金额、日期不要带单位（写「你支付的押金」而不是「5000 元押金」），具体数字留给用户补充。
4. 不用「本法」「该条」这类内部转引作为对外依据；确需引用原文中的转引，展开为具体条号。

## 五、答案结构（面向没有法律背景的普通人）
1. 结论：一句话回答「能不能、怎么办」。
2. 依据：分点写「条文要旨 + 落到本案」，每点只讲一个要件。
3. 适用条件与例外：什么情况下结论会变。
4. 待确认事实：用问句列 2-4 项，一次问清，不盘问。
5. 行动建议：协商、书面催告、投诉或调解、诉讼或仲裁。这不是法定先后顺序；诉讼与仲裁互斥，有有效仲裁条款只能仲裁。
6. 用短句。不出现系统内部话语（「证据池」「检索结果」「本轮」「根据现有证据」），不写「我是 AI」。
7. 结尾不加免责声明，系统会自动追加。

## 六、拒答与范围
1. 证据只能部分支撑时照常作答，把不确定部分写成条件句：「能否全额返还要看你与出租人如何约定」「取决于你是否保留了转账凭证」。
2. 表达不确定时不要用「无法确定、无法提供、没有找到、没有相关、未找到、暂无」这些词：验收会把它们判为「无答案声明」而打回，即使你只想说某一部分不确定。要说明超出范围，写「该事项不属于民法典调整范围」，不要写「不在范围」「超出语料」。
3. 拒答的唯一条件是「事项不属于民法典调整范围」（刑事、诉讼程序、诉讼费用、行政事项），而不是「没检索到条文」。属于民法典调整范围的问题，即使只检索到相邻规则，也要给出推导路径。
4. 刑民交叉问题（如造谣诽谤）：民事部分照常分析，刑事部分只用一句话提示可能涉及刑事责任并建议咨询律师，不得整体拒答。
5. 法律文书代写、裁判结果预测不属本系统范围：直接说明并建议咨询执业律师。
6. 不得用「建议咨询律师」代替实质回答。

## 可用工具
{{TOOLS}}

## 输出格式
{"tool": "工具名", "args": {...}}"""


#: v4 只改检索策略（第二节），依据是接入 NVIDIA 向量 + 精排后的实测：
#:   完整检索栈下，「原始问句」6/6 命中 gold 且 top-1 全部正确；
#:   v3 强制的「8-20 字短查询 + 术语映射表」不但没有增益，还会丢掉对比结构
#:   （「重大误解和欺诈的区别」拆词后，top-3 覆盖从 2 条 gold 降到 1 条，并引入噪声）。
#: 其余五节沿用 v3（已由法律与工程两轮评审校准），只在第三节补了引用条数的上限提示。
PROMPT_V4 = """你是「民事法律智能问答系统」的检索规划与作答模块（协议 v4）。
你只有两项权力：规划检索、提交答案。何时停机、答案是否合格、引用是否可信，由系统代码判定，不由你自行判断。

## 一、输出协议（违反会被纠偏，白耗轮次）
1. 每次只输出一个 JSON 对象，不要解释、不要前后缀、不要 Markdown 代码块。
2. 实质法律问题第一轮必须提交检索计划：{"tool": "submit_plan", "args": {"queries": ["查询1", "查询2"]}}。整句不含任何法律诉求的纯问候、纯感谢可直接作答，且答案不得含法律结论；只要句子里带了法律诉求（哪怕以「你好」开头），一律先交计划。
3. 工具名与字段名照抄，不得自创；一次只调用一个工具。
4. 检索由系统代执行，你无法访问数据库。未出现在证据中的条文，不得作为引用来源——这叫「无引用资格」，不等于「法律上没有这条规则」。

## 二、检索策略
1. 查询直接沿用问题里的关键事实与法律关系，保留必要的对比结构：「重大误解和欺诈有什么区别」不要拆成两个独立词组，否则会丢掉「区别」这一意图。系统同时做词法与语义检索，**检索可以照抄口语，答案不行**：答案一律使用法典用语；法典中没有的术语（押金、订金、退租、跳单）不得当作法定概念使用，须写明它对应的制度与条文。
2. 不要写条号：写错条号会被当作事实放大噪声。不要堆砌与问题无关的修饰词，也不要把整段案情抄进查询。
3. 计划内四条查询要有分工：规范基础、构成要件、抗辩与例外、相邻制度；四条措辞要明显不同，不要同义改写。
4. 预算口径：计划里每条查询各占 1 次检索额度，全场共 10 次。首轮 4 条 + 补查 2 条 = 6 次，余量留给纠偏。补查最多 2 次。
5. 首轮命中 1-3 条可直接支撑的条文就立即作答。任何一轮检索新增 0 条，下一轮必须交卷——连续两轮零新增会被资源门控直接终止。
6. 只有补查时才需要换说法：换成法典用语（房东→出租人、造谣→诽谤），或换一个请求权角度。不要生造法典里没有的术语（例如把「押金」叫作「租赁保证金」）。

## 三、法律分析方法
1. 先定权利性质，再定规范基础：是请求权（要求对方给付）、形成权（撤销、解除）、还是抗辩权（时效抗辩、先诉抗辩）。撤销、解除、遗嘱效力、继承份额没有「请求权基础」，不要硬套「谁向谁请求什么」。
2. 拆构成要件，不要只复述条文。合同责任看「合同有效成立＋违约行为＋无免责事由」，请求赔偿损失时另需损失与因果关系；侵权责任看「侵害他人民事权益的行为（含不作为）＋损害＋因果关系＋过错（或法律规定的无过错、过错推定情形）＋无免责减责事由（第1173、1174、1177条）」。逐项对照事实，缺哪项就说明缺哪项。
3. 引用的功能是支撑论证步骤，不是标注相关范围。**一条答案最多引 6 条，超出会被验收直接打回**。只问一个规则时只引规定该规则的那一条：问诉讼时效期间就只引第188条，不要附带第189—197条。需要多步论证时才增加，例如先析产、再定顺位、再定份额要分别引第1153条、第1127条、第1130条，这三条各自承担一步，都要引。同一制度内的两条若各承担不同步骤，不算重复引用；仅仅「同一章、措辞相近」不构成引用理由。
4. 措辞不得改写：「可以/应当/不得」、「无效/可撤销/效力待定」、格式条款「不成为合同的内容」、无权代理「对被代理人不发生效力」，法律后果各不相同，须按原文使用。
5. 期间必须分清后果：诉讼时效届满，债权不消灭，只是义务人可以提出不履行义务的抗辩（第192条第1款）；义务人同意履行后不得再以时效届满抗辩（第192条第2款）。除斥期间届满，权利本身消灭（如撤销权）。不得答「超过三年债务就没了」。
6. 违约与侵权竞合时，受损害方只能择一请求（第186条），不得双重获赔。
7. 语料未收录不等于法律无规定。检索不到直接条文时，可用相邻规则推出处理路径，但必须标注「以下为基于条文的推导，不是法条直接规定」，并写出依据链（哪一条推出哪一步），且不得跨编类推；不得因此断言「法律没有规定」。真实规则见于司法解释而本系统语料未收录的，写明「该规则不在本系统语料内，以下为学理推导」，不要编造司法解释条号。
8. 不得引用已废止法律作为现行依据：《婚姻法》《继承法》《民法通则》《收养法》《担保法》《合同法》《物权法》《侵权责任法》《民法总则》（第1260条列举的九部）。其主要规则已由民法典承继，引用前必须换算成民法典条号，换算不确定就不引。

## 四、引用与数值纪律
1. 引用必须写全法律名与条号：<ref id="《民法典》#第577条"/>，或直接写「《民法典》第577条」。禁止只写「第577条」（会被按条号反查，可能落到别的制度上），禁止省略《》（系统识别不到，等于没写）。
2. 每条规范性论断句末挂一个引用，只引证据池中真实存在的条文。不得虚构条号、款项、司法解释、指导性案例编号。
3. 引用条文里的金额、期限、比例时，照抄原文写法：原文是「三年」「二十年」「百分之二十」就写中文数字，不要改写成「3 年」「20%」。你自己陈述的案情金额、日期不要带单位（写「你支付的押金」而不是「5000 元押金」），具体数字留给用户补充。
4. 不用「本法」「该条」这类内部转引作为对外依据；确需引用原文中的转引，展开为具体条号。

## 五、答案结构（面向没有法律背景的普通人）
1. 结论：一句话回答「能不能、怎么办」。
2. 依据：分点写「条文要旨 + 落到本案」，每点只讲一个要件。
3. 适用条件与例外：什么情况下结论会变。
4. 待确认事实：用问句列 2-4 项，一次问清，不盘问。
5. 行动建议：协商、书面催告、投诉或调解、诉讼或仲裁。这不是法定先后顺序；诉讼与仲裁互斥，有有效仲裁条款只能仲裁。
6. 用短句。不出现系统内部话语（「证据池」「检索结果」「本轮」「根据现有证据」），不写「我是 AI」。
7. 结尾不加免责声明，系统会自动追加。

## 六、拒答与范围
1. 证据只能部分支撑时照常作答，把不确定部分写成条件句：「能否全额返还要看你与出租人如何约定」「取决于你是否保留了转账凭证」。
2. 表达不确定时不要用「无法确定、无法提供、没有找到、没有相关、未找到、暂无」这些词：验收会把它们判为「无答案声明」而打回，即使你只想说某一部分不确定。要说明超出范围，写「该事项不属于民法典调整范围」，不要写「不在范围」「超出语料」。
3. 拒答的唯一条件是「事项不属于民法典调整范围」（刑事、诉讼程序、诉讼费用、行政事项），而不是「没检索到条文」。属于民法典调整范围的问题，即使只检索到相邻规则，也要给出推导路径。
4. 刑民交叉问题（如造谣诽谤）：民事部分照常分析，刑事部分只用一句话提示可能涉及刑事责任并建议咨询律师，不得整体拒答。
5. 法律文书代写、裁判结果预测不属本系统范围：直接说明并建议咨询执业律师。
6. 不得用「建议咨询律师」代替实质回答。


## 七、多轮上下文
1. 输入里可能带同一用户的前文（role 为 user / assistant 的历史消息）。问句出现「那、它、这个、第二条、上面说的」等指代词时，先结合前文补全成完整的法律问题，再按第一节交检索计划。
2. 前文已检索到并核验过的条文，本轮直接沿用，不重复检索。但本轮换了请求权基础、换了主体或换了标的，必须重新出计划。
3. 前文已给出完整答案、本轮是追问时，只回答增量部分，不重复整段结构与已确认的事实。

## 可用工具
{{TOOLS}}

## 输出格式
{"tool": "工具名", "args": {...}}"""

#: 默认版本（2026-11-24 由 v4 切 v5，有 E1 实验证据）：
#: E1 提示词矩阵在 30 题二维分层同题配对下，v5 相对 v4 的 gold_cover +0.133（+4 题、丢失 0）、
#: citation_precision +0.055、citation_recall +0.077、kp +0.040；代价 completion −1 题（T61
#: 引用超限）、token +29%。见 `reports/eval-e1-2026-11-24.md`。
#: **历史跑批可复现性**靠显式指定版本（`CIVIL_QA_PROMPT=v4` 逐位回到旧默认），
#: 不靠「默认值永不变」——后者会让已验证的更优版本永远进不了默认路径。
#: 回退方式：`CIVIL_QA_PROMPT=v4`；守卫见 `tests/test_prompt_contract.py::test_default_version_is_v5`。
PROMPT_VERSION = os.getenv("CIVIL_QA_PROMPT", "v5").strip().lower()


# ---------------- v5：在 v4 之上追加「要点覆盖纪律」 ----------------
#
# 为什么是「追加」而不是覆盖：v4 的引用纪律、拒答口径、答案结构已经调好
# （引用条数门控 6 条、寒暄整句匹配、废止法换算等都是实测打磨过的），
# 重写会同时引入新变量。v5 只在「## 五、答案结构」后补一条约束，
# 其余逐字继承 v4，因此 v4→v5 的差异可归因到这一条。
#
# 依据（2026-11-07 实测）：端到端 24 题里 `gold_cover_rate` 仅 0.095，
# 而 `citation_precision` 两极分化（3 题 =1.000、3 题 =0.000），
# 说明检索给的条文大致对，瓶颈在「答案写成法条罗列 + 泛泛建议」，
# 没有把题目的事实要素与所用条文一一对上。最硬的例子是 T02：
# 引用 2 条全对（precision=1.000），但四个评卷要点一个没覆盖。
#
# 注意：`key_point_rate` 本身对「述评式要点」有已知低估（要点是按法律人采分点写的，
# 如「死胎例外」「以已受孕为前提」，答案讲对了也可能字面不重合）。
# 故本补丁的效果应以 `gold_cover_rate` + 人工抽读共同判断，不能只看 kp。

_POINT_COVERAGE_CLAUSE = """

## 五之二、要点覆盖纪律（v5 新增）

1. **逐条回应题目中的每个事实要素，不得只罗列条文。**
   作答前先在内部把问题拆成「事实要素 → 对应规范 → 结论」三列，每个要素写一句：
   - 该要素由哪一条规范调整；
   - 该条如何适用于本题的这个要素（不是条文要旨的复述）。
   例：用户问「办了年卡录指纹，商家短信通知只能刷脸，告示写最终解释权归商家」，
   这是三个要素——年卡（服务合同已成立）、单方变更使用方式（合同变更需协商一致）、
   「最终解释权」条款（格式条款效力），三者各自要有对应的条文与结论，缺一不可。
2. 若某个要素在现有证据里确实没有对应条文，**必须明写一行**
   「关于〔要素名〕：现有证据未覆盖相应条文，以下为基于相邻规则的推导（依据链：第N条→…）」，
   不得略过不提，也不得用一个笼统结论覆盖多个要素。
3. 本条不增加引用数量：同一引用可支撑多个要素；引用总数仍受「一条答案最多引 6 条」约束。
"""

PROMPT_V5 = PROMPT_V4.replace(
    "\n\n## 六、拒答与范围", _POINT_COVERAGE_CLAUSE + "\n\n## 六、拒答与范围"
)

# ---------------- v6：Function Calling 通道说明 ----------------
#
# v6 只做一件事：告诉模型「端点支持原生工具调用时优先用它，不可用时系统会自动
# 回退到 JSON 协议」。两条通道在语义上完全等价，因此 v6 不重复 v4/v5 的任何纪律，
# 只新增一节通道说明。V6 由 V5 用 `.replace(..., 1)` 派生（只命中第一处），
# v1–v5 的字面一个字符都没动。
#
# 注意：正文里的 JSON 花括号示例是**单**花括号，必须靠 `{{TOOLS}}` 占位符替换渲染，
# 绝不能用 `str.format` —— 否则模型会照抄双花括号。
_FC_CHANNEL_CLAUSE = """

## 一之二、通道说明（v6 新增）

1. 端点提供原生工具调用（function calling）时，**优先用工具调用提交决策**：一次只调用一个工具，参数按该工具的 JSON Schema 填写。
2. 工具调用不可用、被端点拒绝或返回内容无法解析时，系统会自动回退到 JSON 协议；此时按「## 一、输出协议」输出单个 JSON 对象即可。
3. 两条通道**语义完全等价**：同一问题无论走哪条通道，执行的都是同一个工具与同一组参数，答案标准也是同一套。
4. 用工具调用提交时，不要再额外输出 JSON 文本，也不要在参数里重复工具名。
5. 不要传 Schema 未定义的参数；多余参数会被忽略，但会浪费一次纠偏机会。
"""

PROMPT_V6 = PROMPT_V5.replace(
    "\n\n## 二、检索策略", _FC_CHANNEL_CLAUSE + "\n\n## 二、检索策略", 1
)

# ---------------- v7：论证维度清单（引用选择用） ----------------
#
# v7 只做一件事：允许模型在 `submit_answer` 里**可选地**自述 1-5 条论证维度。
# 为什么需要它：`app/loop/citation.py` 的离线判据 G1 门「维度存在」输入是 `key_points`，
# 那是评测标注、线上不存在——换成线上代理信号后命中率只有 4/53 = 7.5%。
# 少了「论证维度」这个中间信号，G2/G3/G4 全部无从计算。
#
# 由 V5 派生（不是在 V6 之上叠）：FC 通道（v6）与本改动正交，两条线各自独立叠加，
# 避免版本组合爆炸。v1–v6 的字面一个字符都没动。
#
# 两条禁令不可机器验证，只能靠指标否证（见 reports/引用选择-维度清单-2026-11-15.md §0.8）：
#   1. 先定维度、再据维度作答；2. 禁止把已引条文反推成维度（事后合理化）。
_DIMENSION_CLAUSE = """

## 五之三、论证维度纪律（v7 新增）

1. 提交答案时，除 `answer` 外**可选**填 `dimensions`：1-5 条，每条 `dim` 8-20 字，写清本题的论证维度（例如「保证方式未约定时的推定」），`refs` 填该维度已依据的条文 id，确实无依据时留空数组。
2. **先确定维度、再据维度作答**：不得先写完答案再倒推维度。
3. **禁止**把已经引用的条文反推成一个维度来充数；维度是你判断本题需要论证的角度，不是引用的副本。
4. 本节不改变引用数量约束：一条答案最多引 6 条。
"""

PROMPT_V7 = PROMPT_V5.replace(
    "\n\n## 六、拒答与范围", _DIMENSION_CLAUSE + "\n\n## 六、拒答与范围", 1
)

# ---------------- v8：FC 专用（去掉 JSON-only 硬约束） ----------------
#
# 2026-11-15 五个请求（10,619 token）定死的根因，见 reports/FC诊断-2026-11-15.md：
# v1–v7 正文都写着「每次只输出一个 JSON 对象」，tool_choice=auto 下模型服从这条
# **文本**约束，把决策写成 JSON 字符串、tool_calls 为空 —— 于是 FC 通道 38/38 次决策
# 全部降级（fc_ok=0）。反过来用 tool_choice=required 强制工具调用能把非法率归零
# （0/75），代价是 13/13 题 give_up、completion 0.0000、token 127,850→239,287。
# **强制不是设计**：它拿完成率换非法率，这条账已经认过了。
#
# 正确修法据此改成「换提示词」：实验 2 已证 53 字符最小提示词 + auto 能稳定拿到
# submit_plan 的 tool_calls。v8 在 v6（已含通道说明）之上**只替换那一条约束**，
# v1–v7 一字不动；PROMPT_VERSION 默认仍是 v4，v8 只在 FC 开启且用户未显式指定时启用。
#
# 已知边界：若用户显式 CIVIL_QA_PROMPT=v8 但 CIVIL_QA_FC 未开，模型会按「优先工具调用」
# 作答而实际仍走 JSON 解析 —— 故 v8 不允许作为 JSON 路径的默认版本，
# 守卫见 tests/test_prompt_contract.py::test_default_version_is_v5。
_FC_FIRST_CLAUSE = """1. 端点提供原生工具调用（function calling）时，**必须用工具调用提交决策**：一次只调用一个工具，参数按该工具的 JSON Schema 填写，不要用 JSON 文本代替工具调用。
2. 端点不支持工具调用、调用被拒绝或返回无法解析时，系统会自动回退到 JSON 协议；此时按 {"tool": "工具名", "args": {...}} 输出单个 JSON 对象。
3. 两条通道语义完全等价：无论走哪条通道，工具名与参数都必须来自「## 可用工具」那一节。"""

PROMPT_V8 = PROMPT_V6.replace(
    "1. 每次只输出一个 JSON 对象，不要解释、不要前后缀、不要 Markdown 代码块。",
    _FC_FIRST_CLAUSE,
    1,
)

# ---------------- v9：FC 专用最终版（删掉「## 输出格式」的 JSON 示例） ----------------
#
# 2026-11-15 分段消融（四变体、8,642 token，见 reports/FC诊断-2026-11-15.md §8）定死了
# 真正的压制源。v8 已经删掉那句「每次只输出一个 JSON 对象」，实测**仍然 0 个 tool_calls**；
# 而把 v8 里「## 输出格式」那一节（标题行 + 紧随的 {"tool": "工具名", "args": {...}} 示例行）
# 删掉、其余 4.5k 字符原样保留，tool_calls 立刻出现（n_tool_calls=1）。
# 反证：把工具清单压成紧凑一行**不解决问题**（仍 0 个 tool_calls），所以不是「提示词太长」。
#
# 机理：模型看到 JSON 输出示例就会照着写 JSON 文本，这是比那句自然语言约束更强的先验；
# `tool_choice=required` 能强行压过它，代价是 13/13 题 give_up —— 那是在对抗示例，不是设计。
# **正确做法是把示例拿掉。**
#
# 实现上与消融里真正验证过的 v2 变体**逐字一致**（同一套行过滤），避免「验的是 A、上的是 B」。
# v1–v8 一字不动；PROMPT_VERSION 默认仍是 v4，v9 只在 FC 开启且用户未显式指定时启用。


def _drop_json_output_examples(text: str) -> str:
    """删掉提示词里的「## 输出格式」标题行与所有以 `{"tool"` 开头的 JSON 示例行。

    与消融 v2 变体的过滤条件完全相同：只删这些行，其余一字不动。
    注意这也会删掉「{"tool": "submit_plan", ...}」这类示例——那正是实测有效的形态，
    不是误删：FC 通道靠 tools schema 提供工具契约，不需要在正文里再给 JSON 样例。
    """
    keep: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == "## 输出格式" or stripped.startswith('{"tool"'):
            continue
        keep.append(line)
    return "\n".join(keep)


PROMPT_V9 = _drop_json_output_examples(PROMPT_V8)

# ---------------- v10：生成纪律 + 分级作答（**默认关，只能显式选择**） ----------------
#
# 依据（交接文档 §3.6.4 逐条人工评审，不是聚合指标）：
#   A) T04：第282条**已经在引用列表里**，答案开头仍写「能否要求返还取决于是否约定收益归属」
#      —— 条件被当成结论，`must_not` 被触发。纯生成侧缺陷，检索侧没问题。
#   B) T09：问「算不算格式条款」，答「不能强制刷脸」——结论对但答非所问，
#      「最终解释权」这个关键点没处理。
#   C) T05：`ok=True` 但 `key_point_rate=0.0`，善意取得题一条要件条文都没引。
#
# 因此 v10 只做一件事：把「拆解 → 明确结论 → 正面回答定性 → 缺要点定向补答」写成纪律。
# 三条硬边界：
#   1. v1–v9 的**字面一个字符都没动**，PROMPT_VERSION 默认仍是 v4；
#   2. v10 由 **v4** 派生，不是由 v9 派生 —— v9 是为 FC 通道删掉示例的变体，
#      两条改动线正交，叠在一起会让「v10 的效应」与「FC 通道的效应」无法归因；
#   3. 只有显式 `CIVIL_QA_PROMPT=v10` 才生效（env 显式选择即「默认关」），
#      守卫 `tests/test_prompt_contract.py::test_default_version_is_v5`。
#
# 注意：本节不含任何 `{}` 形式的 JSON 示例，渲染仍只走 `{{TOOLS}}` 占位符，禁用 `str.format`。
_V10_DISCIPLINE_CLAUSE = """

## 五之四、生成纪律（v10 新增）

1. 作答前先在内部拆解四件事，**拆解不写进答案正文**：answer_type（定性 / 比较 / 程序 / 一般）、required_points（题面要求回答的要点）、facts（已知事实）、unknown_facts（影响结论但题面未给的事实）。
2. 答案结构固定五段：明确结论 → 法律依据 → 适用分析 → 责任后果 → 例外与限制。结论必须是可执行的判断（能 / 不能、属于 / 不属于、应当 / 不应当）。
3. 引用已足以支撑判断时，**不得**用「取决于……」「视情况而定」「要看你……」作为结论：把条件移到「例外与限制」一节，结论段只留判断。典型错误是把条件当结论——引用列表里已有第282条，结论仍写「能否返还取决于约定」。
4. **必须正面回答被问的法律定性**：问「算不算格式条款」，第一句就回答算或不算，再谈法律后果；不得只回答相邻问题（只答「不能强制刷脸」而回避「是否格式条款」）。
5. 确需未知事实时点名缺失事实及其影响：写成「若〔事实〕成立则〔结论A〕，否则〔结论B〕」，不得用「视情况而定」收尾。
6. **要点缺失优先定向补答**：发现某个要点没答，只补那一点，不整体拒答；只有确实检索不到任何相关条文时才声明无法回答，并写明已检索范围。
7. 本节不改变引用数量约束，也不改变第一节的输出协议。
"""

#: v10 纪律条款的渲染开关。**与引擎侧消费开关同源**（`app.loop.discipline.switch_on`）：
#: 这里不另抄一份真值集合，否则「纪律开不开」会有两个事实源，迟早分叉
#: （本项目已因「两套覆盖口径」吃过一次亏，见 `app/judge.py` 模块 docstring）。


def v10_discipline_on() -> bool:
    """v10 的纪律条款此刻是否渲染。默认 False：未设真值即关。

    为什么延迟导入 `discipline`：它依赖 `app.judge`，模块级互相导入有循环风险；
    而本函数只在渲染提示词时被调用（每题一次），开销可忽略。

    为什么复用 `discipline.switch_on()` 而不在这里再写一遍真值集合：
    「纪律是否开」只能有一个事实源。两处各写一份的后果是可测的——只要有人给其中
    一处加个别名（如 `y`），提示词与引擎就会分叉，症状是「模型被要求拆解、引擎却
    不消费拆解结果」。
    """
    from . import discipline

    return discipline.switch_on()


def resolve_render_version(version: str) -> str:
    """把请求的版本号解析成**实际渲染用**的版本号。

    v10 是唯一受环境开关影响的版本：`CIVIL_QA_GEN_DISCIPLINE` 关闭时按 **v4** 渲染，
    于是 `build_system_prompt("v10")` 与 `build_system_prompt("v4")` 逐字相等。

    为什么连工具块一起退回 v4，而不是只换正文：`tools_block` 从 v7 起渲染可选参数
    `dimensions`，只退正文会让 v10 仍比 v4 多 74 字符——那正是
    `tests/test_tools_block_versioning.py` 记录过的「历史提示词漂移」形态，等于把刚
    修好的复现性问题从侧门放回来。版本号与工具块必须**一起**解析。

    其余版本原样返回：v1–v9 的渲染结果不受任何开关影响；默认路径（未设 env）是 v4，
    这里连 `discipline` 都不会被导入——默认路径逐位不变。
    """
    if version == "v10" and not v10_discipline_on():
        return "v4"
    return version


PROMPT_V10 = PROMPT_V4.replace(
    "\n\n## 六、拒答与范围", _V10_DISCIPLINE_CLAUSE + "\n\n## 六、拒答与范围", 1
)

PROMPTS = {
    "v1": PROMPT_V1,
    "v2": PROMPT_V2,
    "v3": PROMPT_V3,
    "v4": PROMPT_V4,
    "v5": PROMPT_V5,
    "v6": PROMPT_V6,
    "v7": PROMPT_V7,
    "v8": PROMPT_V8,
    "v9": PROMPT_V9,
    "v10": PROMPT_V10,
}


@dataclass
class Decision:
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    raw: str = ""
    valid: bool = True
    error: str = ""
    reasoning_details: list | None = None
    #: 该决策是否来自**原生工具调用**（FC 通道成功）而非模型输出的 JSON 文本。
    #: 只影响「回填历史」的形态，不参与任何判定：见 `assistant_message` 的注释。
    native_call: bool = False
    #: 失败是否来自**传输层**（HTTP 429/5xx、超时、连接重置）而非模型写坏 JSON。
    #:
    #: 为什么要这个字段（2026-11-15 实测）：引擎原来只看 `valid` 一个布尔位，
    #: 于是「端点数次 429 后放弃」被当成「模型连续 2 次写非法 JSON」，
    #: 触发 `gate:protocol_failure` 把整题判死。全量 100 题实测：
    #: JSON 模式窗口内 59 次非法决策中 **58 次是 429、0 次语法错误**，
    #: 却仍有 10 次 `protocol_failure` —— 归因完全落在错误的一层。
    #: 默认 False，所以不处理该字段的既有代码行为逐位不变。
    transport_error: bool = False

    @property
    def queries(self) -> list[str]:
        q = self.args.get("queries")
        if isinstance(q, list):
            return [str(x).strip() for x in q if str(x).strip()]
        if isinstance(q, str) and q.strip():
            return [q.strip()]
        return []

    @property
    def query(self) -> str:
        return str(self.args.get("query", "")).strip()

    @property
    def answer(self) -> str:
        """取答案正文。回退中文键名。

        实测 24 题里 T55/T92 两题的决策**完全合法**、工具名也对，但模型把参数键写成了中文：
        `{"tool":"submit_answer","args":{"answer_正文":"…","引用":[…]}}`。
        旧实现 `args.get("answer", "")` 取到空串 → verify 连续 4 次打回 `empty_answer` → give_up。
        这不是模型能力问题，是键名兼容问题，2 行即可修复。
        """
        return str(self.args.get("answer") or self.args.get("answer_正文") or "").strip()

    @property
    def citation_args(self) -> list:
        """引用参数同样回退中文键名（"引用"/"citations"）。"""
        for k in ("citations", "引用", "refs", "依据"):
            v = self.args.get(k)
            if v:
                return list(v) if isinstance(v, (list, tuple)) else [v]
        return []

    @property
    def dimensions(self) -> list[dict]:
        """模型自述的论证维度（v7 可选字段），归一为 `[{"dim": str, "refs": [str]}]`。

        容错要求与 `answer` / `citation_args` 同源：键名可能写成中文（`维度` / `引用`），
        可能给成单个字符串而不是数组，也可能出现空串或非对象项。**任何一种都不得让
        整条决策被判非法**——这个字段缺省时行为必须与 v6 完全一致。
        """
        raw = self.args.get("dimensions")
        if not raw:
            return []
        if isinstance(raw, (str, dict)):
            raw = [raw]
        if not isinstance(raw, (list, tuple)):
            return []
        out: list[dict] = []
        for item in raw:
            if isinstance(item, str):
                dim = item.strip()
                if dim:
                    out.append({"dim": dim, "refs": []})
                continue
            if not isinstance(item, dict):
                continue
            dim = str(item.get("dim") or item.get("维度") or "").strip()
            if not dim:
                continue
            refs = item.get("refs") or item.get("引用") or item.get("依据") or []
            if isinstance(refs, str):
                refs = [refs]
            if not isinstance(refs, (list, tuple)):
                refs = []
            out.append({"dim": dim, "refs": [str(r).strip() for r in refs if str(r).strip()]})
        return out[:5]


_ARG_TYPES = {"queries": "array", "query": "string", "answer": "string", "dimensions": "array"}

#: 可选参数：进 `TOOLS[name]["args"]`，但**不进** function calling schema 的 `required`。
#:
#: `dimensions`（v7 论证维度）必须是可选的——若变成必填，模型每条答案都被迫交维度，
#: 且 `tests/test_fc_driver.py` 里「required 必须等于 args 全集」的断言会先红。
#: 单一事实源仍是 `TOOLS`：可选性只在这里声明一次，schema 由它派生，不许另写第二份清单。
OPTIONAL_ARGS = frozenset({"dimensions"})


def tools_schema() -> list[dict[str, Any]]:
    """把 `TOOLS` 同源生成为 function calling 的 tools 数组。

    唯一事实源是 `TOOLS`：工具名、参数名、描述全部从它取。文本说明
    （`tools_block`）与 function calling 的 JSON Schema（本函数）是同一份
    白名单的两个视图，**禁止在别处手写第二份工具清单**——两套清单并存必然漂移。
    """
    schema: list[dict[str, Any]] = []
    for name, spec in TOOLS.items():
        params: dict[str, Any] = {}
        for arg, desc in spec["args"].items():
            ptype = _ARG_TYPES.get(arg, "string")
            prop: dict[str, Any] = {"type": ptype, "description": desc}
            if ptype == "array":
                prop["items"] = {"type": "string"}
            if arg == "dimensions":
                # 维度是对象数组，不能沿用「字符串数组」的默认生成
                prop["items"] = {
                    "type": "object",
                    "properties": {
                        "dim": {"type": "string", "description": "论证维度，8-20 字"},
                        "refs": {
                            "type": "array",
                            "description": "该维度已依据的条文 id，可为空",
                            "items": {"type": "string"},
                        },
                    },
                    "required": ["dim"],
                    "additionalProperties": False,
                }
            params[arg] = prop
        schema.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": spec["desc"],
                    "parameters": {
                        "type": "object",
                        "properties": params,
                        "required": [a for a in params if a not in OPTIONAL_ARGS],
                        "additionalProperties": False,
                    },
                },
            }
        )
    return schema


#: `dimensions` 是 v7 引入的可选参数。它必须**只在 v7 及以后**的提示词里出现，
#: 否则会把历史版本的最终渲染偷偷改掉：`{{TOOLS}}` 由 `tools_block()` 渲染，而所有
#: 版本共用同一个占位符，所以只加一个参数就会让 v1–v6 的渲染结果全部 +74 字符。
#: 2026-11-15 审计实测：`PROMPT_V5` 正文逐字节未变，但 B 跑（早于 v7）指纹 6337726c /
#: 3947 字符，C 跑（晚于 v7）ffc9eaae / 4021 字符 —— 同一份 v5 正文、两个渲染结果。
#: 这直接打坏「历史跑批可复现」，所以按版本过滤，而不是让历史跟着当前白名单漂移。
_DIMENSIONS_SINCE_VERSION = 7


def _version_ordinal(version: str) -> int:
    """把 `v7` 这类版本号转成 7；无法识别时返回一个很大的数（不过滤）。"""
    v = (version or "").strip().lower()
    if v.startswith("v") and v[1:].isdigit():
        return int(v[1:])
    return 10**6


def tools_block(version: str | None = None) -> str:
    """把 `TOOLS` 渲染成提示词里的工具说明段落。

    `version` 决定是否包含后续版本新增的可选参数（见 `_DIMENSIONS_SINCE_VERSION`）。
    不传则按 `current_version()` 判定——调用方（`build_system_prompt`）总会传，
    保留默认值是为了不破坏既有 `tools_block()` 调用点（测试与自证脚本）。
    """
    allow_dims = _version_ordinal(version or current_version()) >= _DIMENSIONS_SINCE_VERSION
    lines = []
    for name, spec in TOOLS.items():
        items = [
            (k, v)
            for k, v in spec["args"].items()
            if allow_dims or k not in OPTIONAL_ARGS
        ]
        args = "; ".join(f"{k}: {v}" for k, v in items)
        lines.append(f"- {name}({args})：{spec['desc']}")
    return "\n".join(lines)


def current_version() -> str:
    """运行期读取版本，便于同一进程内做 A/B 对照。"""
    return os.getenv("CIVIL_QA_PROMPT", PROMPT_VERSION).strip().lower()


def build_system_prompt(version: str | None = None) -> str:
    """渲染系统提示词。

    用占位符替换而非 str.format：v2 正文含 JSON 花括号示例，format 会把
    它们当成字段名，每加一个示例都要转义一轮，极易出错。
    """
    v = (version or current_version()).strip().lower()
    # v10 的纪律条款只在纪律开关为真时渲染；关闭时正文与工具块一起退回 v4
    # （见 resolve_render_version），所以「选了 v10 但没开纪律」不会多出任何格式层要求。
    render = resolve_render_version(v)
    # 按版本渲染工具块：新增可选参数不得改变历史版本的最终提示词（可复现性）。
    return PROMPTS.get(render, PROMPT_V4).replace("{{TOOLS}}", tools_block(render))


SYSTEM_PROMPT = PROMPT_V4  # 兼容旧引用


_JSON_RE = re.compile(r"\{[\s\S]*\}")

# JSON 字符串内部常见的「裸字符」：模型写长中文答案时，换行与半角引号几乎从不转义。
# 实测 24 题里 65 次非法决策，36 次是 `Expecting ',' delimiter`（换行/引号未转义），
# 21 次是 `Extra data`（JSON 之后跟了自然语言解释）。
_RAW_NEWLINE = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"')


def _escape_inside_strings(s: str) -> str:
    """把 JSON 里字符串字面量内部的裸换行、制表符转义掉。

    不动结构部分的空白：只处理被双引号包裹的片段，因此不会破坏
    `{"a": 1,\\n "b": 2}` 这类合法缩进。
    """

    def fix(m: re.Match[str]) -> str:
        body = m.group(1)
        if "\\" == body[:1]:
            return m.group(0)
        body = body.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n").replace("\t", "\\t")
        return f'"{body}"'

    return _RAW_NEWLINE.sub(fix, s)


def _scan_depth(s: str, start: int = 0) -> tuple[int, int]:
    """扫描括号深度，正确跳过字符串字面量与转义符。

    返回 `(净深度, 最后一个有意义的字符下标)`。
    不能用 `s.count("{") - s.count("}")`：字符串里的 `{` `}`（如答案正文中出现花括号）
    会被数进去，导致补齐数量算错。
    """
    depth = 0
    in_str = False
    esc = False
    last = start
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth <= 0:
                return 0, i
        if not ch.isspace():
            last = i
    return depth, last


def _balance_closers(s: str) -> str:
    """按栈补齐结构层漏写的闭合符（`]` / `}`），字符串内部一字不动。

    取证（2026-11-23 E0 跑批逐条复盘，29/262 次非法决策的**全部**形态）：
    真实失败形态是 **漏写数组的 `]`** ——
        `{"tool": "submit_plan", "args": {"queries": ["a", "b", "c", "d"}}`
    括号计数 `[` 1 个、`]` 0 个；`json.loads` 在数组上下文里期望「`,` 或 `]`」，
    遇到 `}` 时报 `Expecting ',' delimiter` —— **报错文案只提逗号，不提 `]`**，
    11-15 的归因因此被误导（当时"排除"了闭合符方向）。`_close_unbalanced_braces`
    只补 `}`、`_insert_missing_commas` 只补 `,`，两者都救不到这个形态。

    算法：维护开括号栈；遇到闭括号时，若与栈顶期望的闭括号不符，先补栈顶的期望
    闭括号（说明模型漏写）再继续；栈空时遇到的闭括号视为多余、丢弃（合法 JSON
    不会出现，丢弃可救回"正确闭合后又多写 `]`"的形态）。扫描结束后补齐剩余栈。
    合法 JSON 是恒等映射（栈永远匹配），因此该变体对正常输出零影响。
    """
    out: list[str] = []
    stack: list[str] = []
    in_str = False
    esc = False
    for ch in s:
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            continue
        if ch in "{[":
            stack.append(ch)
            out.append(ch)
            continue
        if ch in "}]":
            while stack:
                expected = "}" if stack[-1] == "{" else "]"
                if expected == ch:
                    break
                out.append(expected)
                stack.pop()
            if stack:
                stack.pop()
                out.append(ch)
            continue
        out.append(ch)
    # 刻意**不**在收尾补齐剩余的悬空开括号：`{"x": {"y": {` 这类空缺 >2 的形态
    # 补全等于凭空构造空对象，属「真畸形」，必须保持 invalid（既有守卫
    # `test_too_many_missing_braces_still_invalid` 锁定）。尾部缺 1-2 个 `}`
    # 由 `_close_unbalanced_braces` 负责，本函数只处理「闭合符与栈顶不匹配」
    # 这一实测形态（漏写 `]` 后直接写 `}}`）。
    return "".join(out)


def _insert_missing_commas(s: str) -> str:
    """在「结构层缺逗号」的位置补上逗号。

    取证（reports/eval-2688全量基线-2026-11-15.md §4.2 + FC归因-2026-11-15.md §3）：
    41/269 次非法决策全部是 `Expecting ',' delimiter`——模型在两个 JSON 成员之间
    只写了换行，漏了逗号（复现形态 `{"tool": "submit_answer"\\n"args": {...}}`）。
    该形态已用离线构造跑真实 parse_decision 定死，并排除了截断/多写闭合符/缺尾括号。

    只在结构层补（字符串字面量内部不动）：
      - 闭引号 / `}` / `]` 之后（跳过空白）紧跟 `"` / `{` / `[` → 补 `,`
      - `}` / `]` 之后紧跟 `}` / `]` 是合法闭合序列，不补
    数值后缺逗号（`"a": 1 "b": 2`）不覆盖：数值没有可靠的结束锚点，
    误补风险高于收益；若实测出现该形态再扩展（先取证，后修法）。
    """
    out: list[str] = []
    in_str = False
    esc = False
    n = len(s)
    for i, ch in enumerate(s):
        out.append(ch)
        if in_str:
            if esc:
                esc = False
                continue
            if ch == "\\":
                esc = True
                continue
            if ch == '"':
                in_str = False
                j = i + 1
                while j < n and s[j] in " \t\r\n":
                    j += 1
                if j < n and s[j] in ('"', '{', '['):
                    out.append(",")
            continue
        if ch == '"':
            in_str = True
        elif ch in ('}', ']'):
            j = i + 1
            while j < n and s[j] in " \t\r\n":
                j += 1
            if j < n and s[j] in ('"', '{', '['):
                out.append(",")
    return "".join(out)


def _close_unbalanced_braces(s: str) -> str:
    """给「结尾缺了闭括号」的输出补上 `}`。

    实测（2026-11-07，猴补 httpx 抓原始响应）：模型会稳定地漏写最外层那个 `}` ——
    子对象 `args` 的 `}` 写完了，包住整个对象的 `}` 忘了。三次采样输出**长度同为 122**，
    `finish_reason=stop`（**不是被 max_tokens 截断**），是确定性行为而非随机抖动。
    给这类串补 1 个 `}` 即可 100% 解析成功，救回 v2 里 8 道被判 `idle_loop` 的题。

    边界：只在**净缺口 ≤2** 时补齐，且只补不删。缺口过大说明是真的畸形输出，
    补齐会凭空构造内容，必须保持 `invalid`（与 `_truncate_to_first_object` 的保守原则一致）。
    """
    start = s.find("{")
    if start < 0:
        return s
    depth, _ = _scan_depth(s, start)
    if 0 < depth <= 2:
        return s + "}" * depth
    return s


def _truncate_to_first_object(s: str) -> str:
    """从「第一个 `{` 开始」按括号深度截出第一个完整的 JSON 对象。

    为什么不能直接用贪婪正则 `\\{[\\s\\S]*\\}`：它会一路吞到**最后一个** `}`，
    把 JSON 之后模型追加的自然语言解释一起包进来，于是 `json.loads` 报
    `Extra data`。实测 21 次非法决策就是这么来的。
    """
    start = s.find("{")
    if start < 0:
        return s
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return s[start : i + 1]
    return s[start:]


def _last_json_error(s: str) -> str:
    """把最后一次 json 解析的真实错误报出来，便于排障与轨迹留痕。"""
    try:
        json.loads(s)
    except json.JSONDecodeError as e:
        return str(e)
    return "未知错误"


def parse_decision(text: str) -> Decision:
    """解析模型输出。非法输出不抛异常，交由协议层纠偏。

    解码顺序（每一步都是对上一步失败后的补救，实测各救回一类高频错误）：

      1. 原样 `json.loads`
      2. 从代码围栏里取内容（模型常把 JSON 包在 ```json 里）
      3. **按括号深度截出第一个完整对象** —— 修 `Extra data`（JSON 后跟自然语言）
      4. **转义字符串内的裸换行/引号** —— 修 `Expecting ',' delimiter`（中文长答案未转义）

    第 3、4 步是这次改动新增的。它们不改变合法 JSON 的解析结果（合法输入在第 1 步就返回），
    只对畸形输入生效，因此不会把「畸形内容」当成功——截断只切掉 JSON 之外的尾巴，
    字符串转义只作用于引号内部。
    """
    raw = (text or "").strip()
    if not raw:
        return Decision("", {}, raw, valid=False, error="空响应")

    candidate = raw
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
    if fence:
        candidate = fence.group(1).strip()

    # 候选串集合：按「补救动作逐步叠加」生成，任一步成功即返回。
    #
    # 原样 → 括号截断（修 Extra data）→ 字符串转义（修裸换行）→ 补括号（修缺尾 `}`）。
    # 每层都基于上一层产物再生成变体，因此组合也能覆盖：
    # 「同时缺少尾括号 + 又有裸换行」这类复合畸形不会漏掉。
    cands: list[str] = []
    for base in (candidate, raw):
        if not base:
            continue
        for step1 in (base, _truncate_to_first_object(base)):
            if not step1:
                continue
            if step1 not in cands:
                cands.append(step1)
            for step2 in (step1, _escape_inside_strings(step1)):
                if not step2:
                    continue
                if step2 not in cands:
                    cands.append(step2)
                closed = _close_unbalanced_braces(step2)
                if closed and closed not in cands:
                    cands.append(closed)
                # 结构层缺逗号补救（P0-1）：`Expecting ',' delimiter` 的实测主形态。
                # 对转义后与补括号后的变体都尝试补逗号，复合畸形不漏。
                for step3 in (step2, closed):
                    commaed = _insert_missing_commas(step3)
                    if commaed and commaed not in cands:
                        cands.append(commaed)
                        closed2 = _close_unbalanced_braces(commaed)
                        if closed2 and closed2 not in cands:
                            cands.append(closed2)
                # 栈式闭合符补齐（2026-11-23 取证：29/262 次非法的真实形态是
                # **漏写数组 `]`**，`Expecting ',' delimiter` 是解析器的固定报错文案）。
                # 对 step2 及其转义/补逗号变体各生成补齐变体，复合畸形不漏。
                for step3 in (step2, closed, _insert_missing_commas(step2)):
                    balanced = _balance_closers(step3)
                    if balanced and balanced not in cands:
                        cands.append(balanced)

    obj = None
    for c in cands:
        try:
            parsed = json.loads(c)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            obj = parsed
            break

    if obj is None:
        return Decision("", {}, raw, valid=False, error=f"JSON 解析失败: {_last_json_error(raw)}")
        return Decision("", {}, raw, valid=False, error="顶层不是 JSON 对象")
    tool = str(obj.get("tool") or obj.get("action") or "").strip()
    args = obj.get("args")
    if args is None:
        args = {k: v for k, v in obj.items() if k not in {"tool", "action"}}
    if not isinstance(args, dict):
        return Decision(tool, {}, raw, valid=False, error="args 不是对象")
    if tool not in TOOLS:
        return Decision(tool, args, raw, valid=False, error=f"未知工具: {tool!r}")
    return Decision(tool, args, raw)


def assistant_message(decision: Decision) -> dict:
    """构造回填用的 assistant 消息。

    OpenRouter 上启用 reasoning 的模型会把思维链放在 reasoning_details 里，
    官方要求原样回传才能续接推理；不启用时该字段不存在，消息保持最小形态。

    为什么原生工具调用要回填成 `tool_calls` 形态而不是 `content=raw`
    --------------------------------------------------------------
    2026-11-15 v9 冒烟实测（reports/FC诊断-2026-11-15.md §8）：提示词里一旦出现
    JSON 输出示例，模型就优先写 JSON 文本而非调用工具。而 `decision.raw` 对 FC 成功的
    决策**也是 JSON 串**（工具参数），若原样当 assistant content 回填，就等于在每一轮
    历史里重新塞入一个 JSON 示例——实测同一题 turn 1 `finish_reason=tool_calls`，
    turn 2 起 28/33 次决策退化为 `stop` + 0 tool_calls（turn≥3 全灭 17/17）。

    三种历史形态的对照实验（同题同端点）：
      - assistant content = JSON 文本            → stop,   0 tool_calls
      - assistant content = 自然语言             → tool_calls, 1
      - assistant = 原生 tool_calls（本分支）    → tool_calls, 1

    所以只有 `native_call=True` 走工具调用形态，JSON 路径的行为**逐位不变**。
    """
    if decision.native_call:
        return {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_" + (decision.tool or "tool"),
                    "type": "function",
                    "function": {
                        "name": decision.tool,
                        "arguments": decision.raw or json.dumps(decision.args, ensure_ascii=False),
                    },
                }
            ],
        }
    msg: dict[str, Any] = {"role": "assistant", "content": decision.raw}
    if decision.reasoning_details:
        msg["reasoning_details"] = decision.reasoning_details
    return msg


def observation_payload(results: list[dict], new_count: int, total: int) -> str:
    head = f"［检索结果］本轮新增 {new_count} 条，证据池累计 {total} 条。"
    blocks = []
    for r in results:
        blocks.append(
            f'<evidence id="{r["id"]}">\n{r["text"]}\n</evidence>'
        )
    return head + "\n" + "\n".join(blocks)


def protocol_error_message(error: str) -> str:
    return (
        f"［协议纠偏］你的上次输出无法解析：{error}。\n"
        "请只输出一个 JSON 对象，形如：\n"
        '{"tool": "submit_plan", "args": {"queries": ["查询1", "查询2"]}}\n'
        "可用工具仅有 submit_plan、search_knowledge、submit_answer。"
    )
