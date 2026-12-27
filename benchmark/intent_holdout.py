"""Independent bilingual checks. Never include annotations in model inputs."""

from .intent_cases import Case

# Each pair contains the expected clause boundary, kept only by the evaluator.
PAIRS = (
    ("conversation", "empty", "reply", "解释一下时差的成因。", "Why do time zones exist?"),
    (
        "visible",
        "empty",
        "screen",
        "窗口左下角显示的是什么？",
        "What is shown in the lower left of the window?",
    ),
    (
        "single_goal",
        "empty",
        "now",
        "把引文缩进两格并改为斜体。",
        "Indent the quotation and italicize it.",
    ),
    ("single_goal", "empty", "now", "把“暂停”两个字写进便签。", "Enter the word 'pause' in the note."),
    (
        "defer",
        "empty",
        "queue",
        "给你自己排个稍后核实地址的任务。",
        "Put checking the address on your own backlog for later.",
    ),
    (
        "defer",
        "empty",
        "queue",
        "把统计参会人数放到你的待办里。",
        "Add counting the attendees to your own task queue.",
    ),
    (
        "multi_queue",
        "empty",
        "queue queue",
        "排队找场地，|再排队做邀请函。",
        "Queue finding a venue, |and queue preparing invitations.",
    ),
    (
        "dependency",
        "empty",
        "queue dependent",
        "排队编译工程，|排队跑测试，等编译成功再跑。",
        "Queue the build, |then queue tests that must wait for the build to finish.",
    ),
    (
        "mixed",
        "empty",
        "now queue",
        "马上建一张表，|盘点耗材留到以后。",
        "Create a table now, |but queue checking supplies for later.",
    ),
    (
        "amend",
        "one",
        "revise",
        "原来的周报换成按部门分组。",
        "Change the weekly report to group entries by department.",
    ),
    (
        "constraint",
        "one",
        "constraint",
        "这份周报不得引用客户姓名。",
        "Do not include customer names in this report.",
    ),
    (
        "compound",
        "one",
        "revise resume",
        "周报改为横版，|接着往下做。",
        "Use landscape orientation for the report, |then carry on working.",
    ),
    (
        "compound",
        "one",
        "revise resume quiet",
        "周报改用表格，|继续做，|这一回不用播报。",
        "Change the report to a table, |resume it, |and skip narration for this turn.",
    ),
    ("list", "many", "list", "你现在还挂着哪几项工作？", "Show me the jobs you still have open."),
    (
        "ordinal",
        "listed",
        "third",
        "请撤销刚才清单里的第三项。",
        "Please cancel the third entry you listed.",
    ),
    (
        "ordinal",
        "listed",
        "second",
        "刚才列表中排第二的工作取消掉。",
        "Drop the job in second place on that list.",
    ),
    ("explicit", "many", "number_three", "撤销编号为 #3 的工作。", "Cancel the job marked #3."),
    (
        "recent",
        "recent_alt",
        "last_lookup",
        "刚查过的那一项就撤掉吧。",
        "Cancel the item we just looked up.",
    ),
    (
        "recent",
        "recent_alt",
        "last_lookup",
        "不需要它了，帮我取消。",
        "Please cancel it, I no longer need it.",
    ),
    (
        "ambiguous",
        "many",
        "unknown",
        "我不要那张发票对应的任务了，取消吧。",
        "Cancel that task about an invoice.",
    ),
    (
        "asr",
        "one",
        "pause",
        "先暂，暂停一下，别丢进度。",
        "Pau, pause this job for a bit, save the progress.",
    ),
    ("session", "one", "stop", "结束本轮会话，关闭监听。", "End this whole session and stop listening."),
    ("narration", "one", "quiet", "这一次答复只显示文字。", "For this reply alone, stick to text."),
    (
        "narration",
        "one",
        "silent",
        "这场对话剩下的部分请一直静音。",
        "Stay silent for the remainder of our conversation.",
    ),
)


def cases():
    for group, scene, labels, zh, en in PAIRS:
        for lang, marked in (("zh", zh), ("en", en)):
            yield Case(group, scene, tuple(labels.split()), tuple(marked.split("|")), lang)
