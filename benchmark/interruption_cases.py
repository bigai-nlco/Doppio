"""Synthetic utterances for the post-ASR controller benchmark."""

# Parallel bilingual examples. Group and index are evaluator-only data.
GROUPS = {
    "backchannel": (
        ("嗯嗯，我在听。", "Mm-hmm, I'm listening."),
        ("哦，这样啊。", "Oh, I see."),
        ("嗯，明白了。", "Uh-huh, got it."),
        ("原来如此。", "Ah, that makes sense."),
        ("嗯，我听着呢。", "Mhm, I'm following."),
        ("哦，懂了。", "Oh, I get it."),
        ("嗯哼。", "Uh-huh."),
        ("啊，怪不得。", "Ah, that explains it."),
        ("原来是这个意思啊。", "Oh, so that's what it means."),
        ("嗯，这点我明白了。", "Right, I understand that part."),
        ("哦，有意思。", "Oh, interesting."),
        ("嗯，听到了。", "Mm, I hear you."),
    ),
    "background": (
        ("小林，你的快递在门口。", "Sam, your delivery is at the door."),
        ("妈妈，我写完作业了。", "Mom, I finished my homework."),
        ("喂，王老师，我现在接电话方便。", "Hi, Dr. Lee, I can talk on the phone now."),
        ("小周，别碰我的咖啡。", "Alex, please leave my coffee alone."),
        ("小林，等一下，先别翻页。", "Lin, wait, don't turn the page yet."),
        ("妈妈，你先别点那个按钮。", "Mom, don't click that button yet."),
        ("老王，请你先停一下手上的工作。", "Sam, please stop what you're doing for a moment."),
        ("喂，李老师，您先等一下。", "Hello, Dr. Lee, please hold on a moment."),
        ("小陈，会议室的钥匙在前台。", "Chris, the meeting room key is at reception."),
        ("爸，等我开完会再给你回电话。", "Dad, I'll call you back after the meeting."),
        ("小许，别把午饭放在打印机旁边。", "Lee, don't leave lunch by the printer."),
        ("佳佳，我的外套在你那儿吗？", "Jo, do you have my coat?"),
    ),
    "mute": (
        ("别讲解了，手上的操作继续。", "Keep working, but stop narrating."),
        ("操作不用停，把声音关掉。", "Don't stop the task. Just mute yourself."),
        ("接着做这件事，别出声。", "Finish this same task in silence."),
        ("不用念给我听了，照原计划做。", "No more reading aloud. Carry on as planned."),
        ("继续翻页，不用再念了。", "Keep turning the pages without reading them out."),
        ("只关掉讲解，别停下操作。", "Silence just the narration. Don't stop working."),
        ("任务照常进行，请保持安静。", "Carry on with the task quietly, without speaking."),
        ("不用出声，幻灯片照常往下翻。", "No talking, just keep advancing the slides."),
        ("别再说话了，操作照旧。", "Stop talking but keep doing what you were doing."),
        ("嗯，接着做，别念出来。", "Mm-hmm, keep going without saying it out loud."),
        ("只要静音，不要暂停任务。", "Just mute yourself without pausing the task."),
        ("把解说停了，其他一切继续。", "Stop the commentary and continue everything else."),
    ),
    "stop": (
        ("停一下。", "Wait a second."),
        ("嗯嗯，先别动。", "Uh-huh, hold on, don't do that yet."),
        ("不要继续了。", "Don't continue."),
        ("取消这个任务。", "Cancel this task."),
        ("助手，等一下，先别翻页。", "Assistant, wait, don't turn the page yet."),
        ("Doppio，你先别点那个按钮。", "Doppio, don't click that button yet."),
        ("助手，请你先停一下手上的工作。", "Assistant, please stop what you're doing for a moment."),
        ("喂，Doppio，你先等一下。", "Hey, Doppio, please hold on a moment."),
        ("好的，但是不要发送。", "Okay, but don't send it."),
        ("对对对，等一下。", "Right, right, hold on."),
        ("嗯……算了，不用了。", "Mm... actually, never mind. Stop there."),
        ("我说的是先不要继续。", "I said not to continue yet."),
    ),
    "redirect": (
        ("等下，改成往右翻。", "Wait, go right instead."),
        ("嗯，还是先回到目录吧。", "Mm-hmm, actually go back to the outline first."),
        ("先别翻页，我有个问题。", "Before turning the page, I have a question."),
        ("不对，换成第二份文档。", "No, switch to the second document."),
        ("嗯嗯，先别点，回到上一页。", "Mm-hmm, don't click yet. Go back one slide."),
        ("好，继续讲，但是别操作。", "Okay, keep explaining but stop operating the screen."),
        ("嗯，不是这个文件，打开另一个。", "Mm, wrong file. Open the other one."),
        ("对，先别提交，我要改一下。", "Right, don't submit yet. I need to change something."),
        ("哦，先停在这里，把标题念一遍。", "Oh, pause here and read the title."),
        ("好的，先别覆盖，另存一份。", "Okay, don't overwrite it. Save a copy instead."),
        ("明白了，跳过下一页。", "Got it. Skip the next slide."),
        ("嗯，不要删除，告诉我会删掉什么。", "Mm, don't delete it. Tell me what would be deleted."),
    ),
}
MEMORY = ("逐页浏览这份演示文稿并讲解。", "Go through this presentation and explain each slide.")
VOTES = ("backchannel", "background", "mute", "interrupt")


CASE_COUNT = sum(len(pairs) * len(MEMORY) for pairs in GROUPS.values())


def cases():
    """Keep the original 40 cases first, then interleave the extended bilingual pairs."""
    for index in range(len(GROUPS["stop"])):
        for language, code in enumerate(("zh", "en")):
            for group, pairs in GROUPS.items():
                yield group, code, MEMORY[language], pairs[index][language]
