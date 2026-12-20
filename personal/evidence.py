"""Local matched openings for a creator to check. No inference of audience identity."""
from .account import avg, distance, dot, recency


QUESTIONS = {
    "talk": ("第一句话让我想起自己的哪次经历？还是只听出了对方要介绍什么？",
             "看见具体处境后，我还想知道解决办法吗？"),
    "animation": ("如果关掉声音，我能从动作看出两个人之间发生了什么吗？",
                  "我会想到谁？下一秒我在等哪一个动作？"),
    "huaguxi": ("熟悉这段的人，在哪一刻认得出来？不熟的人在等什么？",
                 "听到起腔前，画面里有什么让我愿意等？"),
    "lifestyle": ("把音乐、文字和动作连起来，我以为这是什么场面？",
                  "哪句或哪个镜头改变了我的预期，让我想再看一秒？")
}


def compare(history, query, track, mode):
    """Prior-only indices (one-based). Outcomes select contrasts only after matching."""
    image = [distance(r["mem"], query["mem"]) for r in history]
    audio = mode == "noQ"
    if audio:
        sound = [max(0., 1-dot(r["e"],query["e"])) for r in history]
        mi, ms = max(avg(image),1e-8), max(avg(sound),1e-8)
        d = [a/mi + b/ms for a,b in zip(image,sound)]
    else:
        d = image
    nearby = sorted(range(len(d)), key=d.__getitem__)[:5]
    ordered = sorted(nearby, key=lambda i: history[i]["y"])
    low, high = ordered[0], ordered[-1]
    gap = history[high]["y"] - history[low]["y"]
    questions = list(QUESTIONS[track])
    if len(history) > 5 and recency(image) > 0.5:
        questions.append("和最近三个开头放在一起，哪一点让我觉得这次有新东西？")
    return dict(kind="review_questions", basis="image_and_sound" if audio else "image",
                matched=[i+1 for i in nearby], gap_pp=gap, questions=questions,
                contrast=[low+1,high+1] if gap >= 5 else [],
                note="只取相对接近的五条。差距达到五个点才列出两端供复看。问题需要真人验证。")

