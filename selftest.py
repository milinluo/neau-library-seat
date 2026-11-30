#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线自检：不联网，验证 cURL 解析 / body 覆盖 / 结果判定 / 日期替换。"""

import json
import sys

import sniper

CURL = r"""curl 'https://wechat.v2.traceint.com/index.php/graphql/' \
  -H 'accept: application/json, text/plain, */*' \
  -H 'accept-language: zh-CN,zh;q=0.9' \
  -H ':authority: wechat.v2.traceint.com' \
  -H 'content-type: application/json;charset=UTF-8' \
  -H 'cookie: PHPSESSID=abcdef123456; Hm_lvt_abc=1' \
  -H 'origin: https://web.traceint.com' \
  -H 'referer: https://web.traceint.com/' \
  -H 'user-agent: Mozilla/5.0 MicroMessenger/8.0.49' \
  --data-raw '{"query":"mutation{reserve(libId:1,seatId:56)}"}' \
  --compressed"""


def main() -> int:
    tpl = sniper.parse_curl(CURL)
    assert tpl.method == "POST", tpl.method
    assert tpl.url.startswith("https://wechat.v2.traceint.com/"), tpl.url
    assert "PHPSESSID=abcdef123456" in tpl.headers["cookie"], tpl.headers
    assert tpl.headers["content-type"].startswith("application/json")
    assert all(not k.startswith(":") for k in tpl.headers), "HTTP/2 伪首部没被过滤"
    assert "content-length" not in {k.lower() for k in tpl.headers}
    assert tpl.body and "reserve" in tpl.body, tpl.body

    # JSON 覆盖（GUI 改 libId / seatKey 就是走这里）
    merged = sniper.build_body(tpl, {"variables": {"libId": 78}})
    assert '"libId": 78' in merged.replace('"libId":78', '"libId": 78'), merged
    assert "reserve(libId:1,seatId:56)" in merged

    # 表单覆盖
    tpl.body = "libid=1&seatid=56&date=2026-11-22"
    merged = sniper.build_body(tpl, {"seatid": "78"})
    assert "seatid=78" in merged and "libid=1" in merged and "libid=78" not in merged, merged

    # 无 body 的 GET 模板
    get_tpl = sniper.parse_curl("curl 'https://web.traceint.com/api/seat?area=423' -H 'cookie: a=b'")
    assert get_tpl.method == "GET" and get_tpl.body is None, (get_tpl.method, get_tpl.body)

    # 判定
    ok, _, kind = sniper.classify('{"code":0,"msg":"预约成功"}', 200,
                                  {"failure_keywords": ["已满", "已被"]})
    assert ok and kind == "ok", (ok, kind)
    bad, why, kind = sniper.classify('{"code":1,"msg":"该座位已被占用"}', 200,
                                     {"failure_keywords": ["已满", "已被"]})
    assert not bad and kind == "taken" and "已被" in why, (why, kind)
    login, _, kind = sniper.classify("请先登录", 200, {"auth_keywords": ["请先登录"]})
    assert not login and kind == "auth", kind
    early, _, kind = sniper.classify("还未到预约时间", 200,
                                     {"not_yet_keywords": ["未到", "还未到"]})
    assert not early and kind == "early", kind
    dup, _, kind = sniper.classify("请勿重复预约", 200, {"dup_keywords": ["重复"]})
    assert not dup and kind == "dup", kind
    cool, _, kind = sniper.classify("退选或自动释放座位 5 分钟内不可选座!", 200,
                                    {"cooldown_keywords": ["5 分钟", "5分钟"]})
    assert not cool and kind == "cooldown", kind
    redirect, _, kind = sniper.classify("", 302, {})
    assert not redirect and kind == "auth", kind

    # GraphQL（traceint 真实返回结构）
    gql_fail = json.dumps({
        "errors": [{"msg": "操作失败，您已经预约了当前位置哦!", "code": 1}],
        "data": {"userAuth": {"reserve": {"reserueSeat": None}}},
    }, ensure_ascii=False)
    ok3, why3, kind3 = sniper.classify(gql_fail, 200, {"dup_keywords": ["已经预约"]})
    assert not ok3 and kind3 == "dup" and "已经预约" in why3, (why3, kind3)

    gql_taken = json.dumps({"errors": [{"msg": "该座位已被占用", "code": 1}],
                            "data": None}, ensure_ascii=False)
    ok4, _, kind4 = sniper.classify(gql_taken, 200, {"failure_keywords": ["已被"]})
    assert not ok4 and kind4 == "taken", kind4

    gql_ok = json.dumps({"data": {"userAuth": {"reserve": {"reserueSeat": {"id": 9}}}}},
                        ensure_ascii=False)
    ok5, _, kind5 = sniper.classify(gql_ok, 200, {"success_keywords": ["成功"]})
    assert ok5 and kind5 == "ok", (ok5, kind5)

    # URL 路径
    assert sniper.url_path("https://a.com/b?c=1&d=2") == "/b?c=1&d=2"
    assert sniper.url_path("https://a.com") == "/"

    # 日期替换
    import datetime as _dt
    base = _dt.date(2026, 1, 2)
    assert sniper.apply_date_mode('{"date":"2026-11-21"}', "today", base) == '{"date":"2026-01-02"}'
    assert sniper.apply_date_mode('{"date":"2026/11/21"}', "tomorrow", base) == '{"date":"2026/01/03"}'
    assert sniper.apply_date_mode('{"date":"2026-11-21"}', "keep") == '{"date":"2026-11-21"}'
    assert sniper.apply_date_mode(None, "today") is None
    assert sniper.apply_date_mode("no date here", "today") == "no date here"

    print("selftest OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
