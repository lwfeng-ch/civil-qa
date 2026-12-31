"""RBAC 内核：权限点目录、内置角色、菜单投影。

为什么权限点是**代码常量**而不是纯数据
--------------------------------------
权限点必须与「代码里真的有一处 `require_permission("x")`」一一对应。若把它做成
纯数据（只存在于 permissions 表），删除一处检查代码后权限点仍留在表里，运维会
以为「这个能力还在、只是没人用」——那是最难查的一类权限错配。反之，代码常量为
事实源、表只做展示与自定义授权的落点，多出来或少一条都能被
`tests/test_rbac.py` 的「目录 ↔ 端点」双向守卫抓出来。

为什么菜单在后端算而不是前端硬编码
--------------------------------
改造前 `web/src/components/AppSidebar.vue` 有 12 项写死的 NAV，所有登录者看到同一份。
「看得见但点进去 403」与「看不见」在运维体验上是两回事，而**只有后端知道当前用户
有哪个权限点**。所以菜单由 `build_menus(permissions)` 投影出来，前端只负责渲染。
前端仍保留一份同名 NAV 仅用于「404 / 无权限页」这类不依赖身份的外壳兜底。

本模块**不 import store / deps / api**：它是最底层的纯数据与纯函数，
被 store（seed）与 deps（判定）同时引用，一旦反向依赖就会形成循环导入。
"""
from __future__ import annotations

from typing import Iterable

# ---------------------------------------------------------------- 权限点目录

#: (权限点, 显示名, 分组, 说明)
#:
#: 分组只影响前端展示顺序，不参与判定。说明要写「这个权限点能做什么」，
#: 而不是复述名字——后者在授权页上等于没有信息。
PERMISSION_CATALOG: tuple[tuple[str, str, str, str], ...] = (
    ("qa.use", "发起问答", "问答", "提交问题并获得带引用的答案（含多轮追问）"),
    ("qa.history", "本人会话", "问答", "查看与删除自己名下的会话记录"),
    ("admin.dashboard", "控制台概览", "控制台", "查看语料规模、索引状态与最近运行"),
    ("admin.bench", "问答测试台", "控制台", "用脚本化场景跑问答并观察每一轮决策"),
    ("admin.retrieval", "检索调试", "控制台", "查看查询理解、召回明细与元数据先验系数"),
    ("admin.corpus", "语料浏览", "控制台", "按编章筛选、全文检索与条文核对"),
    ("admin.eval", "评测集", "控制台", "跑评测集并查看逐题指标"),
    ("admin.traces", "运行轨迹", "控制台", "查看一行一事件的运行轨迹（不含观测库聚合）"),
    ("admin.config.read", "查看配置", "控制台", "读取参数配置与配置项元数据"),
    ("admin.config.write", "修改配置", "控制台", "修改门控阈值、检索策略等运行参数"),
    ("admin.models", "模型与密钥", "控制台", "切换对话模型、配置个人 API 密钥"),
    ("admin.feedback", "反馈运营", "控制台", "查看、审阅与导出用户反馈"),
    ("admin.users", "用户管理", "身份与审计", "创建用户、改角色、禁用与重置密码"),
    ("admin.roles", "角色权限", "身份与审计", "查看权限点目录、增删自定义角色与授权"),
    ("admin.audit", "审计日志", "身份与审计", "查询登录、越权、配置变更等审计记录"),
    ("monitor.read", "监控只读", "监控", "查看指标看板、调用链路、会话与成本"),
    ("monitor.admin", "监控维护", "监控", "清理过期观测数据（不可逆）"),
)

ALL_PERMISSIONS: frozenset[str] = frozenset(p[0] for p in PERMISSION_CATALOG)

#: 内置角色的默认授权。`admin` 用 `*` 表示全部——写死全量列表会在新增权限点后
#: 悄悄让管理员缺一项，而 `*` 的展开发生在读取时，永远与目录同步。
BUILTIN_ROLES: dict[str, dict] = {
    "admin": {
        "label": "系统管理员",
        "description": "拥有全部权限点，包括用户、角色与审计管理",
        "permissions": ("*",),
    },
    "auditor": {
        "label": "审计员",
        "description": "只读追溯：可看概览、轨迹、语料、审计与监控，可问答，不可改配置与授权",
        "permissions": (
            "qa.use",
            "qa.history",
            "admin.dashboard",
            "admin.traces",
            "admin.corpus",
            "admin.config.read",
            "admin.audit",
            "monitor.read",
        ),
    },
    "user": {
        "label": "普通用户",
        "description": "仅问答与本人会话，看不到控制台与监控",
        "permissions": ("qa.use", "qa.history"),
    },
}

#: 超级角色：权限**恒等于全部权限点**，且其授权集合不可编辑。
#:
#: 为什么必须是读取侧不变量而不是 seed 时展开
#: ----------------------------------------
#: 早期实现在 seed 时把 `*` 展开成当时的 17 个权限点写进 `role_permissions`。
#: 于是给目录新增一个权限点后，`admin` 的集合**不会**包含它——管理员悄悄缺一项，
#: 必须靠一次迁移或手工 SQL 才能补上。这正是「`*` 应该表示全部」这个意图的反面。
#: 现在把这个不变量放到读取侧（`permissions_of` / `role_permissions`）：目录一变，
#: admin 立刻跟着变，零迁移。
#:
#: 代价是 admin 的授权矩阵不可编辑（否则「改成显式集合」会破坏上述不变量）。
#: `app/api/roles.py` 对它的权限修改直接 409 并在界面上禁用勾选框——宁可明确拒绝，
#: 也不要接受一个会被忽略的写入。
SUPERUSER_ROLE = "admin"

#: 注册可选的默认角色白名单。
#:
#: **只有 `user`**。曾经把 `auditor` 也放进来，被测试直接打回（
#: `tests/test_rbac.py::test_registerable_roles_are_non_admin`）：auditor 拥有
#: `admin.audit`，意味着任何人自助注册后就能读全站审计日志——包含其他用户的
#: 登录 IP、失败次数与越权记录。那是**通过公开注册实现的权限提升**，
#: 不是「配置项危险」，而是白名单本身设计错了。
#:
#: 需要 auditor 账号时由管理员在用户管理页创建，或注册后由管理员改角色。
REGISTERABLE_ROLES: frozenset[str] = frozenset({"user"})


def expand(permissions: Iterable[str]) -> frozenset[str]:
    """把 `*` 展开成全部权限点，其余原样保留（未知项忽略）。"""
    out: set[str] = set()
    for p in permissions:
        if p == "*":
            out |= ALL_PERMISSIONS
        elif p in ALL_PERMISSIONS:
            out.add(p)
    return frozenset(out)


# ---------------------------------------------------------------- 菜单投影

#: (分组, 路径, 显示名, 所需权限点, 角标文案)
#:
#: 顺序即前端渲染顺序，与改造前 AppSidebar 的 NAV 完全一致（新增页追加在末尾的
#: 「身份与审计」组）。`flag` 沿用既有的「跑批 / 改配置」角标语义。
MENU_SPEC: tuple[tuple[str, str, str, str, str], ...] = (
    ("问答与质量", "/admin/dashboard", "总览", "admin.dashboard", ""),
    ("问答与质量", "/admin/bench", "单次作答", "admin.bench", ""),
    ("问答与质量", "/admin/retrieval", "法条检索", "admin.retrieval", ""),
    ("问答与质量", "/admin/corpus", "法条浏览", "admin.corpus", ""),
    ("问答与质量", "/admin/feedback", "反馈审阅", "admin.feedback", ""),
    ("问答与质量", "/admin/eval", "质量评测", "admin.eval", "跑批"),
    ("问答与质量", "/admin/traces", "作答记录", "admin.traces", ""),
    ("问答与质量", "/admin/settings", "参数设置", "admin.config.read", "改配置"),
    ("问答与质量", "/admin/models", "模型与密钥", "admin.models", ""),
    ("监控平台", "/obs/overview", "运行概况", "monitor.read", ""),
    ("监控平台", "/obs/traces", "作答明细", "monitor.read", ""),
    ("监控平台", "/obs/sessions", "会话记录", "monitor.read", ""),
    ("监控平台", "/obs/calls", "模型调用", "monitor.read", ""),
    ("身份与审计", "/admin/users", "用户", "admin.users", ""),
    ("身份与审计", "/admin/roles", "角色权限", "admin.roles", ""),
    ("身份与审计", "/admin/audit", "操作日志", "admin.audit", ""),
)

#: 权限点 → 可直接进入的前端路由。用于前端 `router.beforeEach` 与服务端
#: 「菜单 ∩ 路由」一致性守卫：两者不同源时，会出现「菜单里有、路由说没权限」。
PERM_ROUTES: dict[str, str] = {perm: path for _g, path, _l, perm, _f in MENU_SPEC}


def build_menus(permissions: Iterable[str]) -> list[dict]:
    """按权限点投影出菜单树。空组不下发——空标题在侧栏里只是一个突兀的分隔线。"""
    have = frozenset(permissions)
    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for group, path, label, perm, flag in MENU_SPEC:
        if perm not in have:
            continue
        if group not in groups:
            groups[group] = []
            order.append(group)
        item: dict = {"path": path, "label": label}
        if flag:
            item["flag"] = flag
        groups[group].append(item)
    return [{"group": g, "items": groups[g]} for g in order]


def menu_paths(permissions: Iterable[str]) -> frozenset[str]:
    """当前权限点可访问的菜单路由集合（供前端路由守卫与服务端一致性断言共用）。"""
    have = frozenset(permissions)
    return frozenset(path for _g, path, _l, perm, _f in MENU_SPEC if perm in have)
