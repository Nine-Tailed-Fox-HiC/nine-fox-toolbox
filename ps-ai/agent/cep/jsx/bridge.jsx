/*
 * bridge.jsx —— PS-AI 面板被 Photoshop 加载时先跑这里
 *
 * 职责：
 *   1. 注册全局入口 YG，让 CSInterface.evalScript("YG.xxx()") 能调
 *   2. 弹系统文件框拿真实路径（CEP 的 <input type=file> 在 Chromium 安全模型下
 *      拿不到 .path，只有 ExtendScript 的 File.openDialog 能拿到）
 *   3. 把"导出当前文档给 AI / 把 AI 结果贴回图层"这两个高频动作封装好
 *
 * 包根不再写死。CEP 把本文件作为 ScriptPath 加载时 $.fileName 是绝对路径，
 * 形如 <包根>/agent/cep/jsx/bridge.jsx，往上剥三层就是包根。
 */
#target photoshop

var YG = (function () {
    var _root = null;

    /* 从 $.fileName 反推包根：jsx -> cep -> agent -> 包根 */
    function guessRoot() {
        try {
            var f = new File($.fileName);
            var d = f.parent;          // jsx
            d = d.parent;              // cep
            d = d.parent;              // agent
            d = d.parent;              // 包根
            return d.fsName.replace(/\\/g, "/");
        } catch (e) {
            return null;
        }
    }

    function root() {
        if (!_root) { _root = guessRoot(); }
        return _root;
    }

    function tmpDir() {
        var r = root();
        var p = (r ? r : Folder.temp.fsName.replace(/\\/g, "/")) + "/agent/tmp";
        var d = new Folder(p);
        if (!d.exists) { d.create(); }
        return p;
    }

    function activeDoc() {
        if (app.documents.length === 0) { throw new Error("没有打开的文档"); }
        return app.activeDocument;
    }

    return {
        /* ---------- 包根 ---------- */
        setRoot: function (r) {
            if (r) { _root = String(r).replace(/\\/g, "/").replace(/\/+$/, ""); }
            return "YGROOT:" + (_root || "");
        },
        getRoot: function () {
            return "YGROOT:" + (root() || "");
        },

        /* ---------- 文件对话框 ---------- */
        /* 选插件 zip，返回绝对路径；用户取消返回空串 */
        pickZip: function () {
            var f = File.openDialog("选择 PS-AI 插件包（.zip）", "*.zip", false);
            return f ? f.fsName : "";
        },
        /* 选任意文件 */
        pickFile: function (title) {
            var f = File.openDialog(title || "选择文件", "*.*", false);
            return f ? f.fsName : "";
        },
        /* 选文件夹 */
        pickFolder: function () {
            var d = Folder.selectDialog("选择文件夹");
            return d ? d.fsName : "";
        },
        /* 探一个路径存在不存在 */
        exists: function (p) {
            try {
                var f = new File(p);
                if (f.exists) { return "1"; }
                var d = new Folder(p);
                return d.exists ? "1" : "0";
            } catch (e) { return "0"; }
        },
        /* 读一个小文本文件（config.json 之类），读不到返回空串 */
        readText: function (p) {
            try {
                var f = new File(p);
                if (!f.exists) { return ""; }
                f.encoding = "UTF-8";
                if (!f.open("r")) { return ""; }
                var s = f.read();
                f.close();
                return s;
            } catch (e) { return ""; }
        },

        /* ---------- 外部进程 ---------- */
        /* 后台起一个程序，不阻塞 PS。cmd 里带 start /b 才不会弹黑框 */
        run: function (exe, args) {
            try {
                var cmd = '"' + exe + '"' + (args ? " " + args : "");
                app.system(cmd);
                return "YGRUN:" + cmd;
            } catch (e) {
                return "YGERR:" + e.message;
            }
        },

        /* ---------- 面板原来的能力 ---------- */
        ping: function () {
            return "YGPONG:" + app.name + "/" + app.version + "/docs=" + app.documents.length
                 + "/root=" + (root() || "?");
        },

        exportBase: function (name) {
            var src = activeDoc();
            var tmp = src.duplicate();
            tmp.flatten();
            var f = new File(tmpDir() + "/" + (name || "base") + ".png");
            var o = new PNGSaveOptions();
            tmp.saveAs(f, o, true, Extension.LOWERCASE);
            tmp.close(SaveOptions.DONOTSAVECHANGES);
            app.activeDocument = src;
            return "YGBASE:" + f.fsName;
        },

        exportMask: function (name) {
            var src = activeDoc();
            var tmp = src.duplicate();
            tmp.flatten();
            var ch = tmp.channels.add();
            ch.name = "ygsave";
            if (src.selection) {
                tmp.selection.load(tmp.channels[0], SelectionType.REPLACE);
            }
            var c = new SolidColor();
            c.rgb.hexValue = "000000";
            tmp.selection.selectAll();
            tmp.selection.fill(c);
            tmp.selection.deselect();
            var ch2 = tmp.channels[0];
            try { src.selection.store(ch2); } catch (e) { }
            var f = new File(tmpDir() + "/" + (name || "mask") + ".png");
            tmp.saveAs(f, new PNGSaveOptions(), true, Extension.LOWERCASE);
            tmp.close(SaveOptions.DONOTSAVECHANGES);
            app.activeDocument = src;
            return "YGMASK:" + f.fsName;
        },

        applyResult: function (path, layerName) {
            var target = activeDoc();
            var f = new File(path);
            if (!f.exists) { throw new Error("结果文件不存在：" + path); }
            var doc2 = app.open(f);
            var l = doc2.activeLayer.duplicate(target, ElementPlacement.PLACEATBEGINNING);
            l.name = layerName || "AI";
            doc2.close(SaveOptions.DONOTSAVECHANGES);
            app.activeDocument = target;
            return "YGAPPLY:" + l.name;
        },

        doActionById: function (charID) {
            var id = charIDToTypeID(charID);
            executeAction(id, undefined, DialogModes.NO);
            return "YGACTION:" + charID;
        },

        summary: function () {
            var d = activeDoc();
            var layers = [];
            for (var i = 0; i < d.layers.length; i++) { layers.push(d.layers[i].name); }
            return "YGSUM:" + encodeURIComponent(JSON.stringify({
                name: d.name, w: d.width.as("px"), h: d.height.as("px"),
                res: d.resolution, mode: d.mode.toString(), layers: layers
            }));
        }
    };
})();

try { $.writeln(YG.ping()); } catch (e) { }
