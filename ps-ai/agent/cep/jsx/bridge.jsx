/*
 * bridge.jsx —— 面板被 PS 加载时先跑这里
 * 职责：注册一个全局入口 YG，让 CSInterface.evalScript("YG.xxx()") 能调，
 *       并把"导出当前文档给 AI / 把 AI 结果贴回图层"这两个高频动作封装好。
 */
#target photoshop

var YG = (function () {
    var ROOT = "A:/工作区/photoshop";
    var TMP = ROOT + "/agent/tmp";

    function ensureDir(f) {
        var d = new Folder(f);
        if (!d.exists) d.create();
        return d;
    }

    function activeDoc() {
        if (app.documents.length === 0) throw new Error("没有打开的文档");
        return app.activeDocument;
    }

    return {
        /* 版本探针 */
        ping: function () {
            return "YGPONG:" + app.name + "/" + app.version + "/docs=" + app.documents.length;
        },

        /* 导出当前文档的拼合图（给 AI 用） */
        exportBase: function (name) {
            ensureDir(TMP);
            var src = activeDoc();
            var tmp = src.duplicate();
            tmp.flatten();
            var f = new File(TMP + "/" + (name || "base") + ".png");
            var o = new PNGSaveOptions();
            tmp.saveAs(f, o, true, Extension.LOWERCASE);
            tmp.close(SaveOptions.DONOTSAVECHANGES);
            app.activeDocument = src;
            return "YGBASE:" + f.fsName;
        },

        /* 导出选区蒙版：白=要处理，黑=保留 */
        exportMask: function (name) {
            ensureDir(TMP);
            var src = activeDoc();
            var tmp = src.duplicate();
            tmp.flatten();
            var ch = tmp.channels.add();
            ch.name = "ygsave";
            if (src.selection) {
                // 有选区：选区内部填白
                tmp.selection.load(tmp.channels[0], SelectionType.REPLACE);
            }
            var c = new SolidColor();
            c.rgb.hexValue = "000000";
            tmp.selection.selectAll();
            tmp.selection.fill(c);
            tmp.selection.deselect();
            var ch2 = tmp.channels[0];
            try {
                src.selection.store(ch2);
            } catch (e) { }
            var f = new File(TMP + "/" + (name || "mask") + ".png");
            tmp.saveAs(f, new PNGSaveOptions(), true, Extension.LOWERCASE);
            tmp.close(SaveOptions.DONOTSAVECHANGES);
            app.activeDocument = src;
            return "YGMASK:" + f.fsName;
        },

        /* 把结果图作为新图层贴回当前文档 */
        applyResult: function (path, layerName) {
            var target = activeDoc();
            var f = new File(path);
            if (!f.exists) throw new Error("结果文件不存在：" + path);
            var doc2 = app.open(f);
            var l = doc2.activeLayer.duplicate(target, ElementPlacement.PLACEATBEGINNING);
            l.name = layerName || "AI";
            doc2.close(SaveOptions.DONOTSAVECHANGES);
            app.activeDocument = target;
            return "YGAPPLY:" + l.name;
        },

        /* 通用：执行一段 ActionManager 命令（按 charID） */
        doActionById: function (charID) {
            var id = charIDToTypeID(charID);
            executeAction(id, undefined, DialogModes.NO);
            return "YGACTION:" + charID;
        },

        /* 文档摘要（给外部做状态同步） */
        summary: function () {
            var d = activeDoc();
            var layers = [];
            for (var i = 0; i < d.layers.length; i++) layers.push(d.layers[i].name);
            return "YGSUM:" + encodeURIComponent(JSON.stringify({
                name: d.name, w: d.width.as("px"), h: d.height.as("px"),
                res: d.resolution, mode: d.mode.toString(), layers: layers
            }));
        }
    };
})();

/* 面板加载即报到 */
try { $.writeln(YG.ping()); } catch (e) { }
