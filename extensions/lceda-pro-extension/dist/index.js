/**
 * PinBridge — JLCEDA Pro / EasyEDA Pro Extension Entry (v0.4.0)
 * Connects the active JLCEDA Pro Schematic/PCB editor to local PinBridge Studio (http://127.0.0.1:8765).
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    var api = factory();
    for (var k in api) {
      if (Object.prototype.hasOwnProperty.call(api, k)) {
        root[k] = api[k];
      }
    }
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  var STUDIO_BASE = 'http://127.0.0.1:8765';

  async function _checkStudioAlive() {
    try {
      if (typeof eda !== 'undefined' && eda.sys_ClientUrl && typeof eda.sys_ClientUrl.request === 'function') {
        var r = await eda.sys_ClientUrl.request(STUDIO_BASE + '/api/overview', 'GET');
        if (r && typeof r === 'object' && (r.ok === true || r.status === 200 || typeof r.version === 'string')) {
          return true;
        }
        if (typeof r === 'string' && r.trim()) {
          try {
            var parsed = JSON.parse(r);
            if (parsed && (parsed.ok === true || typeof parsed.version === 'string')) return true;
          } catch (_) {}
        }
      }
    } catch (_) {}
    try {
      if (typeof fetch === 'function') {
        var res = await fetch(STUDIO_BASE + '/api/overview', { method: 'GET' });
        return Boolean(res && res.ok);
      }
    } catch (_) {}
    return false;
  }

  function _notifyStudioNotRunning() {
    var msg =
      '未检测到本地 PinBridge Studio（http://127.0.0.1:8765 无响应，端口 8765）。\n\n' +
      '请先启动本地工作台，再点击本扩展菜单：\n' +
      '  1. 双击「PinBridge-一键启动.bat」（默认监听端口 8765）；或在终端执行：\n' +
      '     pinbridge studio --host 127.0.0.1 --port 8765\n' +
      '  2. 等待浏览器打开 http://127.0.0.1:8765 后重试。\n\n' +
      '提示：若 8765 被其他程序占用，一键启动脚本会打印占用诊断并自动回退到空闲端口（如 8766）；' +
      '扩展插件默认直连 8765，使用插件唤起前请先释放 8765。';
    try {
      if (typeof eda !== 'undefined' && eda.sys_Dialog && typeof eda.sys_Dialog.showInformationMessage === 'function') {
        eda.sys_Dialog.showInformationMessage(msg, 'PinBridge Studio 尚未启动（端口 8765）');
        return;
      }
    } catch (_) {}
    _notify(msg.replace(/\n+/g, ' '));
  }

  async function _resolveActiveProjectPath() {
    try {
      if (typeof eda === 'undefined' || !eda.dmt_Project) return '';
      var info = await eda.dmt_Project.getCurrentProjectInfo();
      if (!info) return '';
      var candidates = [info.path, info.projectPath, info.dirPath, info.filePath];
      for (var i = 0; i < candidates.length; i++) {
        if (typeof candidates[i] === 'string' && candidates[i].trim()) {
          return candidates[i].trim();
        }
      }
    } catch (_) {}
    return '';
  }

  async function _openUrl(url, title) {
    try {
      if (typeof eda !== 'undefined' && eda.sys_Window && typeof eda.sys_Window.open === 'function') {
        eda.sys_Window.open(url, '_blank');
        return;
      }
    } catch (_) {}
    try {
      if (typeof window !== 'undefined' && typeof window.open === 'function') {
        window.open(url, '_blank');
        return;
      }
    } catch (_) {}
    try {
      if (typeof eda !== 'undefined' && eda.sys_Dialog && typeof eda.sys_Dialog.showInformationMessage === 'function') {
        eda.sys_Dialog.showInformationMessage(
          '请在浏览器中打开以下地址：\n' + url + '\n\n若本地工作台尚未运行，请先双击「PinBridge-一键启动.bat」。',
          title || 'PinBridge Studio'
        );
      }
    } catch (_) {}
  }

  function _notify(msg) {
    try {
      if (typeof eda !== 'undefined' && eda.sys_Message && typeof eda.sys_Message.showToastMessage === 'function') {
        eda.sys_Message.showToastMessage(msg, 'info', 4);
      }
    } catch (_) {}
  }

  function activate() {
    // Ready when user clicks any PinBridge header menu item
  }

  async function openStudioHome() {
    var alive = await _checkStudioAlive();
    if (!alive) {
      _notifyStudioNotRunning();
      return;
    }
    _notify('正在打开 PinBridge Studio 主工作台...');
    await _openUrl(STUDIO_BASE + '/', 'PinBridge Studio');
  }

  async function inspectCurrentProject() {
    var alive = await _checkStudioAlive();
    if (!alive) {
      _notifyStudioNotRunning();
      return;
    }
    var projPath = await _resolveActiveProjectPath();
    var target = projPath
      ? STUDIO_BASE + '/?from=extension&project=' + encodeURIComponent(projPath)
      : STUDIO_BASE + '/?from=extension&unresolved=1';
    _notify(
      projPath
        ? '已定位当前工程，正在 PinBridge Studio 中体检...'
        : '未自动读取到当前嘉立创工程路径，请在 PinBridge Studio 手动选择工程或主动点选示例板。'
    );
    await _openUrl(target, projPath ? 'PinBridge 工程体检' : 'PinBridge Studio — 请选择目标工程');
  }

  async function openFirmwareAudit() {
    var alive = await _checkStudioAlive();
    if (!alive) {
      _notifyStudioNotRunning();
      return;
    }
    var projPath = await _resolveActiveProjectPath();
    var target = projPath
      ? STUDIO_BASE + '/?from=extension&tab=audit&project=' + encodeURIComponent(projPath)
      : STUDIO_BASE + '/?from=extension&tab=audit&unresolved=1';
    _notify(
      projPath
        ? '正在打开 PinBridge 固件代码反向审计...'
        : '未自动读取到当前工程路径，请先在 PinBridge Studio 手动选择工程后再执行代码反审。'
    );
    await _openUrl(target, 'PinBridge 代码反审');
  }

  async function openFlashBringup() {
    var alive = await _checkStudioAlive();
    if (!alive) {
      _notifyStudioNotRunning();
      return;
    }
    var projPath = await _resolveActiveProjectPath();
    var target = projPath
      ? STUDIO_BASE + '/?from=extension&tab=flash&project=' + encodeURIComponent(projPath)
      : STUDIO_BASE + '/?from=extension&tab=flash&unresolved=1';
    _notify(
      projPath
        ? '正在打开 PinBridge 通电与烧录闭环面板...'
        : '未自动读取到当前工程路径，请先在 PinBridge Studio 手动选择工程后再查看烧录面板。'
    );
    await _openUrl(target, 'PinBridge 烧录与串口验收');
  }

  async function openReviewReport() {
    var alive = await _checkStudioAlive();
    if (!alive) {
      _notifyStudioNotRunning();
      return;
    }
    var projPath = await _resolveActiveProjectPath();
    if (!projPath) {
      _notify('未自动读取到当前嘉立创工程路径，请先在 PinBridge Studio 手动选择或导入目标工程后再导出 A4 评审报告。');
      await _openUrl(STUDIO_BASE + '/?from=extension&unresolved=1', 'PinBridge Studio — 请选择目标工程');
      return;
    }
    var target = STUDIO_BASE + '/api/report/html?project_path=' + encodeURIComponent(projPath);
    _notify('正在为当前工程生成打样前 A4 软硬评审报告...');
    await _openUrl(target, 'PinBridge 打样前评审报告');
  }

  function showAbout() {
    var text =
      'PinBridge v0.4.0 — 面向嘉立创EDA专业版的神经符号软硬协同 AI Agent\n\n' +
      '• 17 款主流/国产 MCU + 20 项确定性硬规则（防炸板 / Type-C 5.1kΩ / 复位 / CH340 V3 / USB D+/D- / LDO / LED / 电容降额）\n' +
      '• 内置多步 ReAct 自主协同 Agent + AI 深度拓扑审查（4 道防幻觉门禁）+ AI 外设业务驱动合成与反审自愈闭环\n' +
      '• 开放式自然语言改板 ECO + 真机 SCH_Source* 自动改线写回\n' +
      '• 本机串口自动探测 + 一键烧录 + 显式 ACK 校验冒烟日志诊断（任何 [FAIL] 即判失败）\n' +
      '• 14 工具标准 MCP Server + 三文档 SKILL 生态包\n\n' +
      '使用前请先双击「PinBridge-一键启动.bat」启动本地工作台（http://127.0.0.1:8765）。\n' +
      '开源仓库：https://github.com/yxwh11888-xy/PinBridge';
    try {
      if (typeof eda !== 'undefined' && eda.sys_Dialog && typeof eda.sys_Dialog.showInformationMessage === 'function') {
        eda.sys_Dialog.showInformationMessage(text, '关于 PinBridge');
        return;
      }
    } catch (_) {}
    _notify('PinBridge v0.4.0 — https://github.com/yxwh11888-xy/PinBridge');
  }

  return {
    activate: activate,
    openStudioHome: openStudioHome,
    inspectCurrentProject: inspectCurrentProject,
    openFirmwareAudit: openFirmwareAudit,
    openFlashBringup: openFlashBringup,
    openReviewReport: openReviewReport,
    showAbout: showAbout,
    _checkStudioAlive: _checkStudioAlive,
  };
});
