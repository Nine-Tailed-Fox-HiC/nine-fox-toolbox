/*
 * 装 PS-AI 优化插件 —— Photoshop 里的入口
 *
 * 用法：Photoshop 菜单 → 文件 → 脚本 → 浏览… → 选这个文件
 *      或者在 文件 → 脚本 里直接看到「装PS-AI插件」（装过一次就有）
 *
 * 它做三件事：
 *   1. 弹一个选文件框，让你选 PS-AI 优化插件的 zip（文件名通常带 PS-AI优化）
 *   2. 把选中的路径交给包里的 装插件.cmd 去装（独立进程，不卡 Photoshop）
 *   3. 弹一个提示，告诉你装完怎么验证
 *
 * 为什么不在 jsx 里直接解压：ExtendScript 没有 zip 解压能力，
 * 而且解压 300 MB 会卡死 Photoshop 主线程。交给外部进程是唯一稳的做法。
 */

#target photoshop

(function () {
    var TITLE = "装 PS-AI 优化插件";

    // ---- 1. 找包根：脚本放在 <包根>\tools\ 或 <包根>\ 下都能认 ----
    function guessRoot() {
        var here = File($.fileName).parent;
        var cands = [
            here,                                   // tools\
            here.parent,                            // 包根\
            here.parent.parent
        ];
        for (var i = 0; i < cands.length; i++) {
            var c = cands[i];
            if (c && File(c.fsName + "/agent/psagent.py").exists) {
                return c;
            }
        }
        return null;
    }

    var root = guessRoot();
    if (!root) {
        alert(TITLE + "\n\n找不到包根（没找到 agent\\psagent.py）。\n\n" +
              "把这个 .jsx 放到包根或包根的 tools 目录下再运行。\n" +
              "当前脚本位置：" + $.fileName);
        return;
    }

    // ---- 2. 选 zip ----
    var startDir = Folder.desktop;
    var zip = File.openDialog("选 PS-AI 优化插件的 zip（文件名通常带 PS-AI优化）", "*.zip", false);
    if (!zip) {
        return;                                  // 用户取消
    }

    // ---- 3. 找 装插件.cmd ----
    var cmds = ["装插件.cmd", "install-plugin.cmd", "install-ai.cmd"];
    var cmdFile = null;
    for (var k = 0; k < cmds.length; k++) {
        var f = File(root.fsName + "/" + cmds[k]);
        if (f.exists) { cmdFile = f; break; }
    }
    // 也可能在 tools 下
    if (!cmdFile) {
        for (var k2 = 0; k2 < cmds.length; k2++) {
            var f2 = File(root.fsName + "/tools/" + cmds[k2]);
            if (f2.exists) { cmdFile = f2; break; }
        }
    }
    if (!cmdFile) {
        alert(TITLE + "\n\n包里没有 装插件.cmd。\n包根：" + root.fsName +
              "\n\n退路：直接双击那个 zip 同级的 装Ps-AI优化.exe。");
        return;
    }

    // ---- 4. 交给外部进程（不阻塞 PS） ----
    var quote = '"';
    var line = 'cmd.exe /c start "" ' + quote + cmdFile.fsName + quote + ' ' + quote + zip.fsName + quote;
    try {
        app.system(line);
    } catch (e) {
        try {
            system.callSystem(line);
        } catch (e2) {
            alert(TITLE + "\n\n起不了外部进程：" + e.toString() + "\n\n" +
                  "退路：手动双击 " + cmdFile.fsName);
            return;
        }
    }

    // ---- 5. 提示 ----
    alert(TITLE + "\n\n已把任务交给外部进程，它会在后台装。\n\n" +
          "要装的文件：\n" + zip.fsName + "\n\n" +
          "装约 300 MB，大概 10~30 秒。装完这样验：\n" +
          "  · 命令行跑：体检.cmd\n" +
          "  · 或问 Agent：plugin.state 看 edition 是不是 full\n" +
          "  · 或看包根下有没有 ai\\server.py\n\n" +
          "如果几秒后弹了一个黑窗口在装，就是对的；装完它会自己关。");
})();
