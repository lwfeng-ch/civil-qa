# -*- coding: utf-8 -*-
"""主体一致性软检查（原型）的离线测试。

真实形态取证：`reports/答案质量人工质检-2026-11-24.md` T46/T47。
"""
from app.verify.subject import check_subject, switch_on


#: 真实条文正文摘录（用于主体信号判定）
TEXTS = {
    1198: "宾馆、商场、银行、车站、机场、体育场馆、娱乐场所等经营场所、公共场所的经营者、管理者或者群众性活动的组织者，未尽到安全保障义务，造成他人损害的，应当承担侵权责任。",
    1199: "无民事行为能力人在幼儿园、学校或者其他教育机构学习、生活期间受到人身损害的，幼儿园、学校或者其他教育机构应当承担侵权责任；但是，能够证明尽到教育、管理职责的，不承担侵权责任。",
    1200: "限制民事行为能力人在学校或者其他教育机构学习、生活期间受到人身损害，学校或者其他教育机构未尽到教育、管理职责的，应当承担侵权责任。",
    1192: "个人之间形成劳务关系，提供劳务一方因劳务造成他人损害的，由接受劳务一方承担侵权责任。提供劳务一方因劳务受到损害的，根据双方各自的过错承担相应的责任。",
}

Q_T47 = "学校在群里号召家长去帮忙搬书，我搬的时候被扎带绊倒骨折了，学校该赔吗？"
Q_T46 = "5岁女儿在舞蹈班练下腰摔倒截瘫，是同班小朋友去拉她导致的，该谁赔？小朋友家有责任吗？"


class TestSubjectMismatch:
    def test_adult_helper_with_minor_articles_flagged(self):
        """T47 形态：成年家长帮工受伤，答案引 1199/1200（未成年人专属主体）→ 报警。"""
        cites = [{"article_no": 1198}, {"article_no": 1199}, {"article_no": 1200}]
        hits = check_subject(Q_T47, cites, TEXTS)
        assert hits == ["subject_mismatch:minor_article_for_adult:1199,1200"]

    def test_correct_article_suppresses_alarm(self):
        """答案已引第 1192 条（成年帮工/劳务正条）→ 不报警（路径找对了）。"""
        cites = [{"article_no": 1192}, {"article_no": 1199}]
        assert check_subject(Q_T47, cites, TEXTS) == []

    def test_minor_victim_not_flagged(self):
        """T46 形态：受害人是 5 岁女儿，引未成年人条文是**正确**的 → 不报警。"""
        cites = [{"article_no": 1199}, {"article_no": 1200}]
        assert check_subject(Q_T46, cites, TEXTS) == []

    def test_no_adult_role_not_flagged(self):
        q = "我在小区被楼上掉的花盆砸伤了，该找谁赔？"
        cites = [{"article_no": 1199}]
        # 「我在…被」命中受害句式，但无成年角色词 → 不判（宁可漏报）
        assert check_subject(q, cites, TEXTS) == []

    def test_empty_citations(self):
        assert check_subject(Q_T47, [], TEXTS) == []

    def test_missing_text_skips(self):
        cites = [{"article_no": 999}]
        assert check_subject(Q_T47, cites, TEXTS) == []


class TestSwitch:
    def test_default_off(self):
        assert switch_on(env={}) is False

    def test_env_on(self):
        assert switch_on(env={"CIVIL_QA_SUBJECT_CHECK": "1"}) is True
