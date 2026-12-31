/**
 * PinBridge — JLCEDA Pro / EasyEDA Pro Extension Entry (v0.5.0)
 * Connects the active JLCEDA Pro Schematic/PCB editor to local PinBridge Studio
 * with smart multi-port discovery across 127.0.0.1:8765..8772 and live /api/health probing.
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
  var STUDIO_HOST = 'http://127.0.0.1';
  var DEFAULT_PORT = 8765;
  var PORT_RANGE = [8765, 8766, 8767, 8768, 8769, 8770, 8771, 8772];
  var STORAGE_KEY = 'pinbridge_studio_preferred_port';
  var _preferredPort = DEFAULT_PORT;
  var _lastActivePort = null;
  var _lastStudioVersion = '';

  function _readStoredPort() {
    try {
      if (typeof localStorage !== 'undefined' && localStorage.getItem) {
        var raw = localStorage.getItem(STORAGE_KEY);
        var n = parseInt(raw, 10);
        if (n >= 1024 && n <= 65535) return n;
      }
    } catch (_) {}
    return _preferredPort;
  }

  function setPreferredPort(port) {
    var n = parseInt(port, 10);
    if (!isNaN(n) && n >= 1024 && n <= 65535) {
      _preferredPort = n;
      try {
        if (typeof localStorage !== 'undefined' && localStorage.setItem) {
          localStorage.setItem(STORAGE_KEY, String(n));
        }
      } catch (_) {}
      return n;
    }
    return _preferredPort;
  }

  function getPreferredPort() {
    return _readStoredPort();
  }

  function _buildProbePorts() {
    var seen = {};
    var out = [];
    var seeds = [_lastActivePort, _readStoredPort()].concat(PORT_RANGE);
    for (var i = 0; i < seeds.length; i++) {
      var p = seeds[i];
      if (typeof p === 'number' && p >= 1024 && p <= 65535 && !seen[p]) {
        seen[p] = true;
        out.push(p);
      }
    }
    return out;
  }

  function _parseHealthPayload(raw, kind) {
    if (!raw) return null;
    var obj = raw;
    if (typeof raw === 'string') {
      try {
        obj = JSON.parse(raw);
      } catch (_) {
        return null;
      }
    }
    if (!obj || typeof obj !== 'object') return null;
    // Unwrap common HTTP client envelopes without trusting HTTP 200 alone
    if (typeof obj.body === 'string' || (obj.body && typeof obj.body === 'object')) {
      return _parseHealthPayload(obj.body, kind);
    }
    if (typeof obj.data === 'string' || (obj.data && typeof obj.data === 'object')) {
      return _parseHealthPayload(obj.data, kind);
    }
    if (kind === 'overview') {
      var hasVer = typeof obj.version === 'string' && obj.version.trim().length > 0;
      var hasPinBridgeOverview =
        Array.isArray(obj.boards) || (Array.isArray(obj.examples) && Array.isArray(obj.chips));
      if (hasVer && hasPinBridgeOverview) {
        return { ok: true, version: obj.version.trim() };
      }
      return null;
    }
    // Strict /api/health verification: require explicit pinbridge-studio service identity
    if (obj.ok === true && obj.service === 'pinbridge-studio') {
      return {
        ok: true,
        version: typeof obj.version === 'string' ? obj.version.trim() : '',
      };
    }
    return null;
  }

  async function _probeEndpoint(url, kind) {
    try {
      if (typeof eda !== 'undefined' && eda.sys_ClientUrl && typeof eda.sys_ClientUrl.request === 'function') {
        var r = await eda.sys_ClientUrl.request(url, 'GET');
        var parsed = _parseHealthPayload(r, kind);
        if (parsed) return parsed;
      }
    } catch (_) {}
    try {
      if (typeof fetch === 'function') {
        var res = await fetch(url, { method: 'GET' });
        if (res && res.ok) {
          var data = null;
          try {
            if (typeof res.json === 'function') {
              data = await res.json();
            } else if (typeof res.text === 'function') {
              data = await res.text();
            }
          } catch (_) {
            return null;
          }
          var p2 = _parseHealthPayload(data, kind);
          if (p2) return p2;
        }
      }
    } catch (_) {}
    return null;
  }

  async function _probePort(port) {
    var base = STUDIO_HOST + ':' + port;
    var health = await _probeEndpoint(base + '/api/health', 'health');
    if (health && health.ok) {
      return { base: base, port: port, version: health.version || '' };
    }
    var overview = await _probeEndpoint(base + '/api/overview', 'overview');
    if (overview && overview.ok) {
      return { base: base, port: port, version: overview.version || '' };
    }
    return null;
  }

  async function _discoverStudioBase() {
    var ports = _buildProbePorts();
    for (var i = 0; i < ports.length; i++) {
      var found = await _probePort(ports[i]);
      if (found) {
        _lastActivePort = found.port;
        _lastStudioVersion = found.version || _lastStudioVersion;
        return found;
      }
    }
    return null;
  }

  async function _checkStudioAlive() {
    var found = await _discoverStudioBase();
    return Boolean(found);
  }

  function _notifyStudioNotRunning() {
    var msg =
      '未检测到运行中的本地 PinBridge Studio（已自动探测端口 8765–8772，均无响应）。\n\n' +
      '请先启动本地 PinBridge Studio，再点击本扩展菜单：\n' +
      '  • Windows 便携包：双击「Launch_PinBridge_Studio.bat」或「PinBridge-一键启动.bat」\n' +
      '  • macOS 便携包：双击「Launch_PinBridge_Studio.command」\n' +
      '  • CLI 终端：pinbridge studio --host 127.0.0.1 --port 8765\n\n' +
      '提示：若默认端口 8765 被其他程序占用，启动器会自动回退到 8766–8772 空闲端口，本插件会自动探测并无感直连！';
    try {
      if (typeof eda !== 'undefined' && eda.sys_Dialog && typeof eda.sys_Dialog.showInformationMessage === 'function') {
        eda.sys_Dialog.showInformationMessage(msg, 'PinBridge Studio 尚未启动（端口 8765–8772）');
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
          '请在浏览器中打开以下地址：\n' + url + '\n\n若本地工作台尚未运行，请先双击「Launch_PinBridge_Studio.bat」或「PinBridge-一键启动.bat」。',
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

  async function showConnectionStatus() {
    var found = await _discoverStudioBase();
    if (!found) {
      _notifyStudioNotRunning();
      return { connected: false, port: null, base: null };
    }
    var verText = found.version ? ' (v' + found.version + ')' : '';
    var msg =
      'PinBridge Studio 已在线' + verText + '\n' +
      '• 当前连接地址：' + found.base + '\n' +
      '• 多端口探测范围：8765–8772（首选端口：' + getPreferredPort() + '）\n' +
      '• 状态：健康（/api/health 正常响应），可直接点击菜单一键体检当前工程。';
    try {
      if (typeof eda !== 'undefined' && eda.sys_Dialog && typeof eda.sys_Dialog.showInformationMessage === 'function') {
        eda.sys_Dialog.showInformationMessage(msg, 'PinBridge Studio 连接状态 — 已就绪');
      } else {
        _notify('PinBridge Studio 已在线 → ' + found.base);
      }
    } catch (_) {
      _notify('PinBridge Studio 已在线 → ' + found.base);
    }
    return { connected: true, port: found.port, base: found.base, version: found.version };
  }

  async function openStudioHome() {
    var found = await _discoverStudioBase();
    if (!found) {
      _notifyStudioNotRunning();
      return;
    }
    _notify('正在打开 PinBridge Studio 主工作台（端口 ' + found.port + '）...');
    await _openUrl(found.base + '/', 'PinBridge Studio');
  }

  async function inspectCurrentProject() {
    var found = await _discoverStudioBase();
    if (!found) {
      _notifyStudioNotRunning();
      return;
    }
    var projPath = await _resolveActiveProjectPath();
    var target = projPath
      ? found.base + '/?from=extension&project=' + encodeURIComponent(projPath)
      : found.base + '/?from=extension&unresolved=1';
    _notify(
      projPath
        ? '已定位当前工程，正在 PinBridge Studio（端口 ' + found.port + '）中体检...'
        : '未自动读取到当前嘉立创工程路径，请在 PinBridge Studio 手动选择工程或主动点选示例板。'
    );
    await _openUrl(target, projPath ? 'PinBridge 工程体检' : 'PinBridge Studio — 请选择目标工程');
  }

  async function openFirmwareAudit() {
    var found = await _discoverStudioBase();
    if (!found) {
      _notifyStudioNotRunning();
      return;
    }
    var projPath = await _resolveActiveProjectPath();
    var target = projPath
      ? found.base + '/?from=extension&tab=audit&project=' + encodeURIComponent(projPath)
      : found.base + '/?from=extension&tab=audit&unresolved=1';
    _notify(
      projPath
        ? '正在打开 PinBridge 固件代码反向审计...'
        : '未自动读取到当前工程路径，请先在 PinBridge Studio 手动选择工程后再执行代码反审。'
    );
    await _openUrl(target, 'PinBridge 代码反审');
  }

  async function openFlashBringup() {
    var found = await _discoverStudioBase();
    if (!found) {
      _notifyStudioNotRunning();
      return;
    }
    var projPath = await _resolveActiveProjectPath();
    var target = projPath
      ? found.base + '/?from=extension&tab=flash&project=' + encodeURIComponent(projPath)
      : found.base + '/?from=extension&tab=flash&unresolved=1';
    _notify(
      projPath
        ? '正在打开 PinBridge 通电与烧录闭环面板...'
        : '未自动读取到当前工程路径，请先在 PinBridge Studio 手动选择工程后再查看烧录面板。'
    );
    await _openUrl(target, 'PinBridge 烧录与串口验收');
  }

  async function openReviewReport() {
    var found = await _discoverStudioBase();
    if (!found) {
      _notifyStudioNotRunning();
      return;
    }
    var projPath = await _resolveActiveProjectPath();
    if (!projPath) {
      _notify('未自动读取到当前嘉立创工程路径，请先在 PinBridge Studio 手动选择或导入目标工程后再导出 A4 评审报告。');
      await _openUrl(found.base + '/?from=extension&unresolved=1', 'PinBridge Studio — 请选择目标工程');
      return;
    }
    var target = found.base + '/api/report/html?project_path=' + encodeURIComponent(projPath);
    _notify('正在为当前工程生成打样前 A4 软硬评审报告...');
    await _openUrl(target, 'PinBridge 打样前评审报告');
  }

  function showAbout() {
    var text =
      'PinBridge v0.5.0 — 面向嘉立创EDA专业版的后 AI 画图防炸板守门员与软硬协同闭环引擎\n\n' +
      '• 17 款主流/国产 MCU + 20+ 确定性硬规则（防炸板 / Type-C 5.1kΩ / 复位 / CH340 V3 / USB D+/D- / LDO / LED / 电容降额）\n' +
      '• 4 套复杂晶振 .eprj3 参考板 + 硬件 CI JUnit 门禁（pinbridge check --junit report.xml）\n' +
      '• 内置多步 ReAct 自主协同 Agent + AI 深度拓扑审查（Gate 1–4 防幻觉门禁）+ AI 外设业务驱动合成与反审自愈\n' +
      '• 真机 SCH_Source* 自动改线写回 + 显式 ACK 校验冒烟日志诊断（任何 [FAIL] 即判失败）\n' +
      '• 智能多端口探测（8765–8772）：8765 被占用时自动无感切至备用端口\n' +
      '• 14 工具标准 MCP Server + 三文档 SKILL 生态包\n\n' +
      '开源仓库：https://github.com/yxwh11888-xy/PinBridge';
    try {
      if (typeof eda !== 'undefined' && eda.sys_Dialog && typeof eda.sys_Dialog.showInformationMessage === 'function') {
        eda.sys_Dialog.showInformationMessage(text, '关于 PinBridge');
        return;
      }
    } catch (_) {}
    _notify('PinBridge v0.5.0 — https://github.com/yxwh11888-xy/PinBridge');
  }

  return {
    activate: activate,
    openStudioHome: openStudioHome,
    inspectCurrentProject: inspectCurrentProject,
    openFirmwareAudit: openFirmwareAudit,
    openFlashBringup: openFlashBringup,
    openReviewReport: openReviewReport,
    showConnectionStatus: showConnectionStatus,
    setPreferredPort: setPreferredPort,
    getPreferredPort: getPreferredPort,
    showAbout: showAbout,
    _checkStudioAlive: _checkStudioAlive,
    _discoverStudioBase: _discoverStudioBase,
    PORT_RANGE: PORT_RANGE,
  };
});
