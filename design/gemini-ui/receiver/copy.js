/* Generated from docs/17 JSON. Do not hand-edit. */
window.OneShotReceiverCopy = Object.freeze({
  "consent.eyebrow": "本次任务目标",
  "consent.title": "本次任务目标",
  "consent.lead": "只在这台电脑上做下面这一件事，不会远程控制你的电脑。",
  "consent.goal_label": "这次要做的事",
  "consent.points": [
    "只做这一件事，不会动你的其它文件",
    "每一步都显示在这个窗口里，随时能停",
    "做完才生成记录，发不发由你决定"
  ],
  "consent.note_label": "1（可选）",
  "consent.note_placeholder": "例如：压缩包在 D 盘的「下载」里",
  "consent.accept": "我已同意，开始吧",
  "consent.reject": "我不同意，退出",
  "consent.footnote": "退出立刻关闭，不对此电脑进行更改",
  "consent.err_connect": "准备文件缺失。请重新下载换联系技术人员。",
  "main.window_title": "Solstice · 工作中",
  "main.status.running": "工作中",
  "main.status.waiting": "等待回答",
  "main.status.paused": "已暂停",
  "main.status.done": "已完成",
  "main.meta.rounds": "第 {n} 步",
  "main.meta.elapsed": "已用 {time}",
  "main.btn.pause": "暂停",
  "main.btn.stop": "停止",
  "main.link.goal": "本次任务信息",
  "main.link.shots": "已截图 {n} 张",
  "main.footer.kill": "Ctrl+Alt+Q 立即停止",
  "main.footer.input_hint": "本次工作仅允许回答问题，不支持主动输入",
  "main.hint.mouse": "接下来的工作会暂时接管您的鼠标键盘，点「停止」就能立刻拿回控制权。",
  "main.err_stuck": "本次操作失败，失败步骤为第「{step}」步。请点击停止键并将相关日志发送给技术人员。",
  "ask.eyebrow": "请回答该问题",
  "ask.hint": "此回答仅用于本电脑上的工作",
  "ask.placeholder": "在这里回答您的答案（不知道时可以写不知道）",
  "ask.submit": "提交",
  "ask.pending": "已收到回答，处理中",
  "ask.err_no_answer": "请回答问题，不知道时可以填写「不知道」",
  "ask.examples": [
    {
      "scenario": "找不到文件",
      "question": "我在下载文件夹里没找到那个压缩包，它可能在别的地方吗？",
      "placeholder": "例如：在 D 盘的新建文件夹里 / 我拖到桌面了"
    },
    {
      "scenario": "需要密码",
      "question": "这个压缩包要密码才能打开，密码是什么？",
      "placeholder": "直接写你看到的就行，例如：没有密码 / 密码是 1234"
    },
    {
      "scenario": "默认安装位置",
      "question": "安装时它问装到哪，直接用默认位置可以吗？",
      "placeholder": "例如：默认就行 / 装到 D 盘"
    },
    {
      "scenario": "同名文件夹",
      "question": "桌面上已经有同名的文件夹了，要覆盖还是换个名字？",
      "placeholder": "例如：换个名字 / 覆盖旧的"
    },
    {
      "scenario": "要用户点一下",
      "question": "安装向导弹出来了，需要点一下「下一步」，你点完告诉我一声。",
      "placeholder": "例如：点完了 / 没看到下一步"
    },
    {
      "scenario": "完成后确认",
      "question": "文件已经放好了，你在桌面上能看到「项目资料」这个文件夹吗？",
      "placeholder": "例如：看到了 / 没看到"
    }
  ],
  "progress.title": "正在处理",
  "progress.body": "已经在把文件放到桌面上了，大约还要一两分钟，你可以先去忙别的。",
  "progress.hint": "这里会安静处理，不会弹窗打扰你。",
  "progress.percent": "{n}%",
  "progress.eta": "预计还要 {time}",
  "progress.steps": [
    "找文件",
    "确认内容",
    "开始处理",
    "检查结果",
    "收尾"
  ],
  "done.title": "已经做完了",
  "done.summary": "{what}",
  "done.file_label": "本次记录.zip",
  "done.file_hint": "里面是刚才每一步做了什么",
  "done.open": "打开记录",
  "done.finish": "完成并退出",
  "done.quiet": "直接关闭",
  "done.note": "记录只存在这台电脑上，发不发由你决定。",
  "err.file_missing": "没找到要处理的文件。它应该在 {path}，你看看是不是换了位置。",
  "err.need_password": "这个压缩包需要密码才能打开。",
  "err.no_permission": "这一步要管理员权限，现在没有。可以右键用管理员身份重新打开，或者让对方换个做法。",
  "err.open_failed": "装好了，但打开的时候又出错了。记录里留了当时的画面。",
  "err.timeout": "到时间限制了，停在「{step}」这一步。记录已经保存。",
  "err.max_rounds": "试的次数用完了，停在「{step}」这一步。记录已经保存。",
  "err.report_failed": "记录没能生成，但事情已经办完了，可以直接退出。",
  "err.report_failed_note": "如果对方需要看过程，把你的情况直接告诉他就行。",
  "stop.confirm_title": "现在就停吗？",
  "stop.confirm_body": "停下后，已经做的不会自动撤回。记录会保留在这台电脑上，你可以发给对方。",
  "stop.confirm_yes": "停下来",
  "stop.confirm_no": "继续做完",
  "stop.done": "已停止，记录保留在这台电脑上。",
  "refuse.exit": "已关闭，没有留下任何文件。",
  "builder.title": "新建一个任务",
  "builder.lead": "用大白话写清楚要做什么，再定怎样算完成。打包发给对方，对方打开就能用。",
  "builder.btn.build": "生成安装包",
  "builder.btn.cancel": "取消",
  "builder.hint.locked": "生成后目标就固定了，不能再改。",
  "builder.err_build": "打包没成功，检查网络后重试。"
});
