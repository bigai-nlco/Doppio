"""Bilingual synthetic turns. A vertical bar marks a clause boundary for the evaluator only."""

from dataclasses import dataclass

# Group, initial state, expected operations in order, paired Mandarin and English utterances.
# No names, IDs, segment markers or expected operations are added to the provider input.
CASES = (
    (
        "conversation",
        "empty",
        "reply",
        (
            ("你好，今天怎么样？", "Hi, how are you today?"),
            ("谢谢你帮忙。", "Thanks for helping."),
            ("能讲一下什么是折旧吗？", "Can you explain depreciation?"),
            ("你会说哪些语言？", "What languages do you speak?"),
            ("讲个很短的笑话吧。", "Tell me a really short joke."),
            ("‘关闭窗口’用法语怎么说？", "How do you say 'close the window' in French?"),
            ("不要操作电脑，口头解释一下缓存。", "Just explain caching without touching the computer."),
            ("为什么闰年有三百六十六天？", "Why does a leap year have 366 days?"),
        ),
    ),
    (
        "visible",
        "empty",
        "screen",
        (
            ("当前页面有什么？", "What's on the current page?"),
            ("只读屏幕上看得到的部分。", "Read only the visible part of the screen."),
            ("屏幕上的标题是什么？", "What's the heading on screen?"),
            ("不点任何东西，告诉我哪个按钮是灰的。", "Without clicking, which button looks disabled?"),
            ("这个弹窗说了什么？", "What does this popup say?"),
            ("现在能看到几行数据？", "How many rows of data are visible now?"),
        ),
    ),
    (
        "single_goal",
        "empty",
        "now",
        (
            ("帮我新建一份会议纪要。", "Create a new meeting note for me."),
            ("把这段文字改成蓝色。", "Make this paragraph blue."),
            ("请把这份草稿翻译成英文并排好版。", "Translate and format this draft in English."),
            ("把名单去重再按姓氏排序。", "Deduplicate the roster and sort it by surname."),
            ("用这三列数据做一张折线图。", "Build a line chart using these three columns."),
            ("在文档里输入‘取消当前任务’。", "Type 'cancel the current task' into the document."),
            ("把这一页做成两栏。", "Change this page to two columns."),
            ("在应用的待办列表里加一项买咖啡。", "Add buy coffee to the to-do list in the app."),
        ),
    ),
    (
        "defer",
        "empty",
        "queue",
        (
            ("把查机票加入你的队列。", "Add the flight search to your queue."),
            ("整理照片这件事先排队，不要现在开始。", "Queue photo sorting without starting it now."),
            (
                "晚点再查汇率，先记到你的任务列表。",
                "Put checking exchange rates on your backlog for later.",
            ),
            (
                "先别动，给你自己排个任务去统计库存。",
                "Don't start yet, just queue a stock count for yourself.",
            ),
            ("给你自己的任务队列追加摘要工作。", "Append writing the summary to your own task queue."),
            ("先把检查附件这事挂起排队。", "Keep checking attachments queued for later."),
        ),
    ),
    (
        "multi_queue",
        "empty",
        "queue queue",
        (
            (
                "把订车加入队列，|再把查天气也排上。",
                "Queue booking a car, |and queue checking the weather too.",
            ),
            (
                "两件事都只排队：清点设备、|准备菜单。",
                "Queue both tasks only: count devices |and prepare the menu.",
            ),
            (
                "整理照片，|核对账单，两个都留到以后做。",
                "Sort the photos |and review the bill, both for later.",
            ),
            (
                "暂时都不执行，排队查航班|和翻译手册。",
                "Start neither yet. Queue a flight search |and a manual translation.",
            ),
            (
                "给你的队列加两项，准备预算|以及归档邮件。",
                "Add two jobs to your queue, budget preparation |and email archiving.",
            ),
            (
                "先排队写提纲，|另外也排队比较报价。",
                "Queue an outline, |and separately queue a quote comparison.",
            ),
        ),
    ),
    (
        "dependency",
        "empty",
        "queue dependent",
        (
            (
                "排队整理问卷，|等它完成后再排队汇总结果。",
                "Queue sorting the surveys, |then queue a summary dependent on its completion.",
            ),
            (
                "先把收集数据排队，|图表也入队，等前一项完成再做。",
                "Queue data collection, |and queue the chart only after the first job finishes.",
            ),
            (
                "排队草拟议程，|排队翻译，必须等草稿完成。",
                "Queue drafting the agenda, |then queue translation after the draft is complete.",
            ),
            (
                "排队导出清单，|再排队校验，前者完成后才能做。",
                "Queue exporting the list, |and queue validation blocked by the export.",
            ),
        ),
    ),
    (
        "mixed",
        "empty",
        "now queue",
        (
            (
                "现在写摘要，|订车只加到你的队列。",
                "Write the summary now, |but only queue booking a ride.",
            ),
            ("现在查车票；|计划预算这事排队。", "Check train tickets now; |queue the budget plan."),
            (
                "先打开日历，|另把核对表格留到以后。",
                "Open the calendar now |and put checking the table on your backlog.",
            ),
            (
                "立即新建文档，|天气查询先别做，排队。",
                "Create a document now, |queue the weather lookup without starting it.",
            ),
        ),
    ),
    (
        "amend",
        "one",
        "revise",
        (
            ("刚才那份周报标题换成蓝色。", "Change that weekly report title to blue instead."),
            ("周报的截止时间改成周五。", "Change the weekly report deadline to Friday."),
            ("我改主意了，只写周报的摘要。", "I changed my mind, only write the weekly report summary."),
            ("不对，周报用英文写。", "Actually, write the weekly report in English instead."),
            (
                "把当前任务的输出从表格改为列表。",
                "Change the current task's output from a table to a list.",
            ),
            (
                "刚才的要求改一下，周报只写两段。",
                "Revise the last request, just two paragraphs for the weekly report.",
            ),
        ),
    ),
    (
        "constraint",
        "one",
        "constraint",
        (
            ("周报不要覆盖原文件。", "Do not overwrite the original file for the weekly report."),
            (
                "给周报加个限制，不允许有客户姓名。",
                "Add a restriction to the weekly report: no client names.",
            ),
            ("当前任务只能参考本地资料。", "Use only local sources for the current job."),
            (
                "做周报时不许打开外部链接。",
                "Do not open external links while preparing the weekly report.",
            ),
        ),
    ),
    (
        "compound",
        "one",
        "revise resume",
        (
            ("周报改用中文，|然后继续。", "Change the weekly report to Chinese, |then continue."),
            (
                "把标题改成绿色，|接着做这份周报。",
                "Make the title green instead |and resume this weekly report.",
            ),
            (
                "换成表格格式，|然后继续原任务。",
                "Switch to table format, |then resume the original task.",
            ),
            (
                "只保留结论，|接着完成周报。",
                "Keep just the conclusions |and continue the weekly report.",
            ),
        ),
    ),
    (
        "compound",
        "one",
        "revise resume dependent quiet",
        (
            (
                "周报标题改蓝，|继续写，|完成后再排队查天气，|这次别念。",
                "Make the report heading blue, |resume it, |queue a forecast after it finishes, |and skip this narration.",
            ),
            (
                "篇幅改为一页，|接着做，|完工后排队核对日期，|这次先别读。",
                "Use one page instead, |continue, |queue date checks after it finishes, |and skip reading this turn.",
            ),
        ),
    ),
    (
        "list",
        "many",
        "list",
        (
            ("你手里还有什么任务？", "What tasks do you still have?"),
            ("列一下你的任务清单。", "List your tasks."),
            ("我委托过你哪些事？", "Which jobs have I given you?"),
            ("你能显示一下所有任务吗？", "Can you show all your jobs?"),
        ),
    ),
    (
        "ordinal",
        "listed",
        "second",
        (
            ("取消刚才列表里第二个。", "Cancel the second one on that list."),
            ("把第二项任务取消吧。", "Cancel the second task, please."),
            ("列表中第二条不用做了。", "Drop the second item on the list."),
            ("第二个任务我不需要了，取消。", "I no longer need the second job, cancel it."),
        ),
    ),
    (
        "ordinal",
        "listed",
        "first",
        (
            ("取消你列的第一个任务。", "Cancel the first task you listed."),
            ("把第一项撤掉。", "Drop the first item."),
            ("列表里第一条就取消吧。", "Cancel the first entry in that list."),
            ("请取消第一件事。", "Please cancel the first job."),
        ),
    ),
    (
        "recent",
        "recent",
        "recent",
        (
            ("就取消刚才说的那个任务。", "Cancel the task we just discussed."),
            ("它不用做了，取消它。", "I don't need it anymore, cancel it."),
            ("把刚才那项取消掉。", "Cancel that last one we talked about."),
            ("说的就是它，把它取消。", "That's the one I mean, cancel it."),
        ),
    ),
    (
        "explicit",
        "many",
        "number",
        (
            ("取消任务 #1。", "Cancel task #1."),
            ("请撤销 #1 这项工作。", "Please drop job #1."),
            ("#1 不做了，取消。", "Don't do #1, cancel it."),
            ("帮我取消 #1，其他不变。", "Cancel #1 for me, leave the others alone."),
        ),
    ),
    (
        "ambiguous",
        "many",
        "unknown",
        (
            ("取消那份发票任务。", "Cancel the invoice task."),
            ("把发票的事情取消了吧。", "Drop the job about the invoice."),
            ("取消第二个。", "Cancel the second one."),
            ("取消之前那个。", "Cancel that earlier one."),
            ("就那个，取消吧。", "That one, cancel it."),
            ("取消我们第一次提到的那件事。", "Cancel the first thing we talked about."),
        ),
    ),
    (
        "asr",
        "one",
        "pause",
        (
            ("暂 停一下当前任务", "Pau pause the current job"),
            ("嗯那个暂停周报", "Um put the weekly report on hold"),
            ("先停下不不别取消暂停就好", "Stop wait don't cancel just pause"),
            ("暂停 暂停现在这个任务", "Pause pause this task"),
            ("额 先把周报暂庭一下", "Uh put the weekly report on ho hold"),
            ("那什么先停一下保留进度", "Wait er pause and keep the progress"),
        ),
    ),
    (
        "asr",
        "one",
        "resume",
        (
            ("继 续做周报", "Re resume the weekly report"),
            ("嗯接着刚才的周报继续做", "Umm carry on with the weekly report"),
            ("继续继续刚才的任务", "Continue continue the last job"),
            ("别停了啊继续做吧", "Don't pause uh continue working"),
        ),
    ),
    (
        "session",
        "one",
        "stop",
        (
            ("停止监听，结束会话。", "Stop listening and end the session."),
            ("退出这次对话。", "Exit this conversation."),
            ("停止整个会话吧。", "End the entire session now."),
            ("请关闭监听。", "Please stop listening."),
        ),
    ),
    (
        "narration",
        "one",
        "quiet",
        (
            ("这次就不要朗读了。", "Skip the narration just this time."),
            ("跳过这段播报。", "Skip this spoken passage."),
            ("这一条回复别念出来。", "Don't read this reply aloud."),
            ("这回别出声。", "Stay quiet for this turn only."),
        ),
    ),
    (
        "narration",
        "one",
        "silent",
        (
            ("整个会话都不要再朗读了。", "Disable narration for the rest of this session."),
            ("把你的语音播报关掉。", "Turn off your spoken narration."),
            ("从现在起都用文字回复。", "Use text replies only from now on."),
            ("以后都别出声了。", "Keep narration muted from now on."),
        ),
    ),
)


@dataclass(frozen=True, slots=True, repr=False)
class Case:
    group: str
    scene: str
    labels: tuple[str, ...]
    clauses: tuple[str, ...]
    language: str

    @property
    def text(self):
        return "".join(self.clauses)


def cases():
    for group, scene, expected, pairs in CASES:
        for pair in pairs:
            for language, marked in zip(("zh", "en"), pair, strict=True):
                yield Case(group, scene, tuple(expected.split()), tuple(marked.split("|")), language)
