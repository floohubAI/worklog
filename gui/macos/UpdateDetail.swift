import AppKit
import UserNotifications

private let category = "worklog-update"
private let programs = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

private func componentName(_ component: String) -> String {
    ["cli": "CLI／Skill", "codex": "Codex GUI", "dsh": "DeepSeek Harness",
     "opencode": "OpenCode"][component] ?? component
}

struct UpdateSnapshot: Decodable {
    let state: String
    let installations: [Installation]?

    struct Installation: Decodable {
        struct Channel: Decodable {
            let kind: String
            let source: String?
            let selector: String?
            let ref: String?
            let archive_path: String?

            var detail: String {
                let label = [
                    "release": "正式发布", "registry": "软件包注册表", "git": "Git",
                    "fixed": "固定版本或 Git 引用", "unknown": "未知"
                ][kind] ?? "未知"
                return [label, source, ref, selector, archive_path].compactMap { $0 }.joined(separator: " · ")
            }
        }

        struct Attempt: Decodable {
            let at: String
            let status: String
        }

        struct Target: Decodable { let version: String }
        struct Evidence: Decodable {
            let installed_path: String?
            let installed_paths: [String]?
            let config_paths: [String]?
            let plugin_id: String?
        }

        let component: String
        let installation_id: String
        let installed_version: String?
        let target: Target?
        let channel: Channel
        let evidence: Evidence
        let status: String
        let message: String?
        let last_success: Attempt?

        static func label(_ status: String) -> String {
            [
                "pending": "尚未检查", "update_available": "有更新", "up_to_date": "暂无可用新版",
                "manual": "需手动处理", "locked": "已锁定", "failed": "最近一次检查失败"
            ][status] ?? "无法判断"
        }

        var detail: String {
            let name = componentName(component)
            let locations = evidence.installed_paths ?? []
            let location = evidence.installed_path ?? locations.first
            var lines = [
                [name, evidence.plugin_id].compactMap { $0 }.joined(separator: " · "),
            ]
            if let location { lines.append("安装位置　\(location)") }
            if let profiles = evidence.config_paths, !profiles.isEmpty {
                lines.append("配置　\(profiles.joined(separator: " · "))")
            } else if location == nil {
                lines.append(String(installation_id.suffix(12)))
            }
            lines.append(contentsOf: [
                "已安装版本　\(installed_version ?? "无法确认")",
                "\(status == "failed" && target != nil ? "上次确认的目标版本" : "目标版本")　\(target?.version ?? "暂无")",
                "渠道　\(channel.detail)", "状态　\(Self.label(status))",
            ])
            if let message { lines.append(message) }
            if let last_success {
                let iso = ISO8601DateFormatter()
                iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
                let date = iso.date(from: last_success.at)
                    ?? ISO8601DateFormatter().date(from: last_success.at)
                let time = date.map { DateFormatter.localizedString(from: $0, dateStyle: .medium, timeStyle: .short) }
                    ?? last_success.at
                lines.append("上次成功检查　\(time) · \(Self.label(last_success.status))")
            }
            return lines.joined(separator: "\n")
        }
    }

    var detail: String {
        guard state == "ready", let installations else { return "无法读取本机更新状态。请重新打开详情。" }
        return installations.isEmpty ? "暂未识别到已安装的 workLog 组件。"
            : installations.map(\.detail).joined(separator: "\n\n")
    }
}

private struct UpdateTransaction: Decodable {
    struct Item: Decodable {
        let installation_id: String
        let component: String
        let installed_version: String?
        let target_version: String?
        let channel: UpdateSnapshot.Installation.Channel
        let state: String
        let message: String?
        let host_reload: String?
        let retryable: Bool
        let retry_installation_ids: [String]?
        let installation_path: String?

        var name: String {
            "\(componentName(component)) · \(installation_path ?? installation_id)"
        }

        var summary: String {
            [name, "原版本　\(installed_version ?? "无法确认")",
             "目标版本　\(target_version ?? "暂无")", "渠道　\(channel.detail)"].joined(separator: "\n")
        }

        var detail: String {
            let label = [
                "planned": "待确认", "manual": "需手动处理", "installed": "已写入新版",
                "waiting": "等待退出", "failed": "更新失败", "rolled_back": "已恢复原版本",
                "confirmation_required": "需要重新确认", "recovery_required": "需要恢复",
                "working": "正在更新", "pending": "等待处理"
            ][state] ?? "无法判断"
            var lines = [summary, "状态　\(label)"]
            if let message { lines.append(message) }
            if state == "installed", let host_reload {
                let host = host_reload == "codex" ? "Codex" : componentName(host_reload)
                lines.append("请重新打开 \(host) 以加载新版。重开前仍可能使用原版本。")
            }
            return lines.joined(separator: "\n")
        }
    }

    let state: String
    let message: String?
    let plan_id: String?
    let items: [Item]

    var active: Bool { ["working", "busy"].contains(state) }

    var status: String {
        let label = [
            "idle": "当前没有更新操作。", "no_updates": "当前没有可自动安装的更新。",
            "ready": "更新预览已准备好。", "working": "正在处理本机更新，请稍候…",
            "busy": "另一个更新操作正在进行，请稍候…", "complete": "本次更新已完成。",
            "partial": "本次更新仍有未完成项。", "waiting": "请完全退出指定客户端，再重试相关项目。",
            "confirmation_required": "安装或可用目标已变化。请重新预览并确认。",
            "unavailable": "无法读取或处理本机更新。"
        ][state] ?? "无法判断更新状态。"
        return [label, message].compactMap { $0 }.joined(separator: "\n")
    }

    var validPlanID: String? {
        guard let plan_id,
              plan_id.range(of: #"\A[a-f0-9]{32}\z"#, options: .regularExpression) != nil else { return nil }
        return plan_id
    }

    var confirmablePlan: String? {
        guard state == "ready", items.contains(where: { $0.state == "planned" }) else { return nil }
        return validPlanID
    }

    var previewDetail: String {
        let planned = items.filter { $0.state == "planned" }.map {
            [$0.summary, $0.message].compactMap { $0 }.joined(separator: "\n")
        }
        let manual = items.filter { $0.state == "manual" }.map(\.detail)
        var sections: [String] = []
        if !planned.isEmpty {
            sections.append((["本次确认的更新"] + planned).joined(separator: "\n\n"))
        }
        if !manual.isEmpty {
            sections.append((["需手动处理"] + manual).joined(separator: "\n\n"))
        }
        return sections.joined(separator: "\n\n")
    }

    func retryScope(for item: Item) -> [Item] {
        let ids = item.retry_installation_ids ?? [item.installation_id]
        guard validPlanID != nil, item.retryable, !active,
              ids.contains(item.installation_id), Set(ids).count == ids.count else { return [] }
        let scope = ids.compactMap { id in items.first { $0.installation_id == id } }
        return scope.count == ids.count ? scope : []
    }

    func retryDetail(for item: Item) -> String? {
        let scope = retryScope(for: item)
        guard !scope.isEmpty else { return nil }
        let action = item.state == "recovery_required"
            ? "将先恢复以下安装。确认范围仍有效时会继续重试。" : "将处理以下已确认的安装"
        return ([action] + scope.map(\.name)).joined(separator: "\n")
    }

    var detail: String {
        items.map(\.detail).joined(separator: "\n\n")
    }
}

private func accountHome(_ supplied: String? = nil) -> URL? {
    if let supplied, !supplied.hasPrefix("/") { return nil }
    let candidate = supplied.map { URL(fileURLWithPath: $0, isDirectory: true).standardizedFileURL }
        ?? FileManager.default.homeDirectoryForCurrentUser
    let expected = candidate.appendingPathComponent(".agents/skills/worklog/native/workLog Updates.app")
    return expected.resolvingSymlinksInPath().path == Bundle.main.bundleURL.resolvingSymlinksInPath().path
        ? candidate : nil
}

private struct NotificationJob {
    let receiptDirectory: String
    let count: Int
    let identifier: String
    let home: URL

    init?(_ arguments: [String]) {
        guard arguments.count == 5, arguments[0] == "--notify",
              arguments[1].range(of: #"^request-[a-z0-9_]{8}$"#, options: .regularExpression) != nil,
              let count = Int(arguments[2]), count > 0,
              arguments[3].range(of: #"^worklog-update-[a-f0-9]{64}$"#, options: .regularExpression) != nil,
              let home = accountHome(arguments[4]) else { return nil }
        self.receiptDirectory = arguments[1]
        self.count = count
        self.identifier = arguments[3]
        self.home = home
    }
}

private enum TransactionAction {
    case status, preview, apply(String), retry(plan: String, installationID: String)

    var arguments: [String] {
        switch self {
        case .status: return ["status"]
        case .preview: return ["preview"]
        case let .apply(plan): return ["apply", "--plan", plan]
        case let .retry(plan, id): return ["retry", "--plan", plan, "--installation-id", id]
        }
    }

    var permitsTimeout: Bool {
        switch self {
        case .status: return true
        case .preview, .apply, .retry: return false
        }
    }
}

private func runUpdateService<Result: Decodable>(
    _ scriptName: String, _ action: [String], home: URL?, permitsTimeout: Bool
) throws -> Result {
    guard let home else { throw CocoaError(.fileNoSuchFile) }
    let script = home.appendingPathComponent(".agents/skills/worklog/scripts/\(scriptName)")
    let child = Process()
    child.executableURL = URL(fileURLWithPath: "/usr/bin/env")
    child.arguments = ["python3", "-E", "-s", "-B", script.path] + action + ["--home", home.path]
    var environment = ProcessInfo.processInfo.environment
    environment["PATH"] = (environment["PATH"].map { $0 + ":" } ?? "") + programs
    environment["HOME"] = home.path
    child.environment = environment
    // A private temporary file never leaves this process waiting for a pipe to close.
    var template = (NSTemporaryDirectory() + "/worklog-update-XXXXXX").utf8CString
    let fd = template.withUnsafeMutableBufferPointer { path -> Int32 in
        guard let address = path.baseAddress else { return -1 }
        let descriptor = mkstemp(address)
        if descriptor >= 0 { unlink(address) }
        return descriptor
    }
    guard fd >= 0 else { throw CocoaError(.fileWriteUnknown) }
    let output = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    child.standardOutput = output
    child.standardError = FileHandle.nullDevice
    let finished = DispatchSemaphore(value: 0)
    child.terminationHandler = { _ in finished.signal() }
    try child.run()
    if permitsTimeout {
        guard finished.wait(timeout: .now() + 8) == .success else {
            if child.isRunning { kill(child.processIdentifier, SIGKILL) }
            throw URLError(.timedOut)
        }
    } else {
        finished.wait()
    }
    try output.seek(toOffset: 0)
    return try JSONDecoder().decode(Result.self, from: output.readToEnd() ?? Data())
}

private func readStatus(_ home: URL?) throws -> UpdateSnapshot {
    try runUpdateService("worklog_update.py", ["status"], home: home, permitsTimeout: true)
}

private func transaction(_ action: TransactionAction, home: URL?) throws -> UpdateTransaction {
    try runUpdateService("worklog_update_transaction.py", action.arguments, home: home,
                         permitsTimeout: action.permitsTimeout)
}

private struct ProjectUpgrade: Decodable {
    let name: String
    let project_path: String
    let project_id: String
    let data_generation: String
    let schema_version: Int
    let target_schema: Int
    let backup_directory: String

    var detail: String {
        [name, project_path, "数据库版本　schema \(schema_version) → \(target_schema)",
         "备份目录　\(backup_directory)"].joined(separator: "\n")
    }

    var upgradeArguments: [String] {
        ["project-upgrade", "--project-path", project_path, "--project-id", project_id,
         "--data-generation", data_generation, "--schema-version", String(schema_version),
         "--target-schema", String(target_schema)]
    }
}

private struct ProjectUpgradeStatus: Decodable {
    let state: String
    let projects: [ProjectUpgrade]?
    let message: String?
    let last_migration: ProjectUpgradeReceipt?
}

private struct ProjectUpgradeReceipt: Decodable {
    let state: String
    let message: String?
    let backup_path: String?
    let project_name: String?

    var detail: String {
        let backup = backup_path.map { "备份文件　\($0)" }
        let fallback = state == "upgraded" ? "项目数据库已升级。" : "项目数据库升级未完成。"
        return [message ?? fallback, backup].compactMap { $0 }.joined(separator: "\n")
    }
}

private func readProjects(_ home: URL?) -> ProjectUpgradeStatus? {
    try? runUpdateService("worklog_update_transaction.py", ["project-status"], home: home,
                          permitsTimeout: true)
}

private func configureDetail(_ view: NSScrollView) {
    if let text = view.documentView as? NSTextView {
        text.isEditable = false
        text.isRichText = false
        text.textContainerInset = NSSize(width: 8, height: 8)
        text.font = .systemFont(ofSize: NSFont.systemFontSize)
    }
}

final class UpdateDetailApp: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    private let center = UNUserNotificationCenter.current()
    private let refreshButton = NSButton(title: "刷新", target: nil, action: nil)
    private let previewButton = NSButton(title: "预览更新", target: nil, action: nil)
    private let retryButton = NSButton(title: "重试所选安装", target: nil, action: nil)
    private let retryPicker = NSPopUpButton()
    private let retryControls = NSStackView()
    private let upgradeProjectButton = NSButton(title: "升级所选项目库", target: nil, action: nil)
    private let projectPicker = NSPopUpButton()
    private let projectControls = NSStackView()
    private let notificationButton = NSButton(title: "允许系统通知", target: nil, action: nil)
    private let notificationState = NSTextField(wrappingLabelWithString: "")
    private let detail = NSTextView.scrollableTextView()
    private var detailHome: URL? = accountHome()
    private var window: NSWindow?
    private var snapshot: UpdateSnapshot?
    private var receipt: UpdateTransaction?
    private var projects: [ProjectUpgrade] = []
    private var projectLookupMessage: String?
    private var projectResult: String?
    private var upgradingProject = false
    private var request: UUID?
    private var notice: String?
    private var previewText: String?

    private func showDetail() {
        if window == nil {
            let view = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 660, height: 490),
                                styleMask: [.titled, .closable, .resizable, .miniaturizable],
                                backing: .buffered, defer: false)
            view.title = "workLog 更新详情"
            view.minSize = NSSize(width: 430, height: 320)
            view.center()
            view.isReleasedWhenClosed = false
            let content = view.contentView!
            refreshButton.target = self
            refreshButton.action = #selector(refresh)
            previewButton.target = self
            previewButton.action = #selector(preview)
            retryButton.target = self
            retryButton.action = #selector(retry)
            retryPicker.target = self
            retryPicker.action = #selector(showRetryScope)
            retryPicker.setAccessibilityLabel("选择要重试的安装")
            retryPicker.cell?.lineBreakMode = .byTruncatingMiddle
            retryPicker.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            upgradeProjectButton.target = self
            upgradeProjectButton.action = #selector(confirmProjectUpgrade)
            projectPicker.target = self
            projectPicker.action = #selector(showProject)
            projectPicker.setAccessibilityLabel("选择要升级数据库的项目")
            projectPicker.cell?.lineBreakMode = .byTruncatingMiddle
            projectPicker.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
            notificationButton.target = self
            notificationButton.action = #selector(requestPermission)
            let controls = NSStackView(views: [refreshButton, previewButton, notificationButton])
            controls.spacing = 8
            retryControls.orientation = .horizontal
            retryControls.spacing = 8
            retryControls.addArrangedSubview(retryPicker)
            retryControls.addArrangedSubview(retryButton)
            projectControls.orientation = .horizontal
            projectControls.spacing = 8
            projectControls.addArrangedSubview(projectPicker)
            projectControls.addArrangedSubview(upgradeProjectButton)
            let layout = NSStackView(views: [controls, notificationState, detail, projectControls, retryControls])
            layout.orientation = .vertical
            layout.alignment = .leading
            layout.spacing = 10
            layout.translatesAutoresizingMaskIntoConstraints = false
            content.addSubview(layout)
            NSLayoutConstraint.activate([
                layout.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 18),
                layout.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -18),
                layout.topAnchor.constraint(equalTo: content.topAnchor, constant: 16),
                layout.bottomAnchor.constraint(equalTo: content.bottomAnchor, constant: -16),
                detail.widthAnchor.constraint(equalTo: layout.widthAnchor),
                notificationState.widthAnchor.constraint(equalTo: layout.widthAnchor),
                projectControls.widthAnchor.constraint(lessThanOrEqualTo: layout.widthAnchor),
                retryControls.widthAnchor.constraint(lessThanOrEqualTo: layout.widthAnchor),
            ])
            configureDetail(detail)
            window = view
        }
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
        refresh()
        readPermission()
    }

    private var selectedRetry: UpdateTransaction.Item? {
        guard let id = retryPicker.selectedItem?.representedObject as? String else { return nil }
        return receipt?.items.first { $0.installation_id == id }
    }

    private var selectedProject: ProjectUpgrade? {
        guard let path = projectPicker.selectedItem?.representedObject as? String else { return nil }
        return projects.first { $0.project_path == path }
    }

    private func presentProjects(_ status: ProjectUpgradeStatus?) {
        let previous = selectedProject?.project_path
        if let status, status.state == "ready", let found = status.projects {
            projects = found
            projectLookupMessage = status.message
        } else {
            projects = []
            projectLookupMessage = status?.message ?? "无法读取项目数据库的升级状态。请刷新后重试。"
        }
        projectPicker.removeAllItems()
        for project in projects {
            projectPicker.addItem(withTitle: "\(project.name) · \(project.project_path)")
            projectPicker.lastItem?.representedObject = project.project_path
            projectPicker.lastItem?.toolTip = project.project_path
            if previous == project.project_path, let choice = projectPicker.lastItem { projectPicker.select(choice) }
        }
    }

    private func present(_ result: UpdateTransaction) {
        let previous = selectedRetry?.installation_id
        receipt = result
        retryPicker.removeAllItems()
        for item in result.items where !result.retryScope(for: item).isEmpty {
            retryPicker.addItem(withTitle: item.name)
            retryPicker.lastItem?.representedObject = item.installation_id
            retryPicker.lastItem?.toolTip = item.name
            if item.installation_id == previous, let choice = retryPicker.lastItem { retryPicker.select(choice) }
        }
    }

    private func render(scrollToTop: Bool = false) {
        let canUpdate = request == nil && receipt?.active == false && receipt?.state != "unavailable"
        refreshButton.isEnabled = request == nil
        previewButton.isEnabled = canUpdate
        retryControls.isHidden = retryPicker.numberOfItems == 0
        retryPicker.isEnabled = canUpdate
        retryButton.isEnabled = canUpdate && selectedRetry != nil
        let canUpgradeProject = request == nil && receipt?.active != true
        projectControls.isHidden = projects.isEmpty
        projectPicker.isEnabled = canUpgradeProject
        upgradeProjectButton.isEnabled = canUpgradeProject && selectedProject != nil
        var sections = [notice].compactMap { $0 }
        if let projectResult { sections.append(projectResult) }
        if let project = selectedProject {
            sections.append("\(projects.count) 个项目需要升级数据库\n\n\(project.detail)")
        }
        if let projectLookupMessage { sections.append(projectLookupMessage) }
        if let previewText, !previewText.isEmpty { sections.append(previewText) }
        if let receipt {
            if receipt.state != "idle" { sections.append(receipt.status) }
            if let item = selectedRetry, let scope = receipt.retryDetail(for: item) {
                sections.append(scope)
                retryButton.title = item.state == "recovery_required" ? "恢复并重试" : "重试所选安装"
            }
            if !receipt.items.isEmpty {
                let heading = ["idle", "no_updates"].contains(receipt.state) ? "安装提示" : "更新结果"
                sections.append("\(heading)\n\n\(receipt.detail)")
            }
        }
        if let snapshot { sections.append("本机已安装的组件\n\n\(snapshot.detail)") }
        if let text = detail.documentView as? NSTextView {
            text.string = sections.joined(separator: "\n\n")
            if scrollToTop { text.scrollRangeToVisible(NSRange(location: 0, length: 0)) }
        }
    }

    private func startRequest(_ message: String?) -> UUID? {
        guard request == nil else { return nil }
        let token = UUID()
        request = token
        notice = message
        previewText = nil
        render(scrollToTop: message != nil)
        return token
    }

    private func readAgainWhileActive() {
        guard receipt?.active == true else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) {
            if self.window?.isVisible == true, self.receipt?.active == true { self.refresh() }
        }
    }

    @objc private func refresh() {
        guard let token = startRequest(receipt == nil ? "正在读取本机更新状态…" : nil) else { return }
        let home = detailHome
        DispatchQueue.global(qos: .userInitiated).async {
            let result = try? transaction(.status, home: home)
            let projects = readProjects(home)
            // Wait for the active writer before inspecting installed files again.
            let status = result?.active == true ? nil : try? readStatus(home)
            DispatchQueue.main.async {
                guard self.request == token else { return }
                self.request = nil
                if let status { self.snapshot = status }
                if let result { self.present(result) }
                if self.projectResult == nil, let last = projects?.last_migration, let name = last.project_name {
                    self.projectResult = "\(name)\n\(last.detail)"
                }
                self.presentProjects(projects)
                self.notice = result == nil ? "无法读取本机更新回执。请刷新后重试。" : nil
                if status == nil, result?.active == false, self.snapshot == nil {
                    self.notice = "无法读取本机安装状态。请刷新后重试。"
                }
                self.render()
                self.readAgainWhileActive()
            }
        }
    }

    @objc private func preview() {
        guard previewButton.isEnabled, let token = startRequest("正在准备更新预览…") else { return }
        let home = detailHome
        DispatchQueue.global(qos: .userInitiated).async {
            let result = try? transaction(.preview, home: home)
            DispatchQueue.main.async {
                guard self.request == token else { return }
                if let result, let plan = result.confirmablePlan, let window = self.window, window.isVisible {
                    self.confirm(result, plan: plan, in: window, token: token)
                } else {
                    self.request = nil
                    self.notice = result?.status ?? "无法准备更新预览。请刷新后重试。"
                    self.previewText = result?.previewDetail
                    if let result, result.active || result.items.contains(where: { $0.state == "recovery_required" }) {
                        self.present(result)
                    }
                    self.render()
                    self.readAgainWhileActive()
                }
            }
        }
    }

    private func confirm(_ result: UpdateTransaction, plan: String, in window: NSWindow, token: UUID) {
        let alert = NSAlert()
        alert.messageText = "确认更新 workLog"
        alert.informativeText = "更新器会等待运行中的客户端完全退出。请在安装完成后重新打开需要使用的客户端。"
        let confirmButton = alert.addButton(withTitle: "确认更新")
        confirmButton.keyEquivalent = ""
        alert.addButton(withTitle: "取消").keyEquivalent = "\u{1b}"
        let details = NSTextView.scrollableTextView()
        details.frame = NSRect(x: 0, y: 0, width: 540, height: 275)
        configureDetail(details)
        (details.documentView as? NSTextView)?.string = result.previewDetail
        alert.accessoryView = details
        alert.beginSheetModal(for: window) { response in
            guard self.request == token else { return }
            self.request = nil
            if response == .alertFirstButtonReturn {
                self.perform(.apply(plan), message: "正在处理已确认的更新…")
            } else {
                self.notice = "已取消更新。"
                self.render()
            }
        }
    }

    @objc private func showRetryScope() {
        render(scrollToTop: true)
    }

    @objc private func showProject() {
        render(scrollToTop: true)
    }

    @objc private func confirmProjectUpgrade() {
        guard upgradeProjectButton.isEnabled, let project = selectedProject, let window, window.isVisible,
              let token = startRequest(nil) else { return }
        let alert = NSAlert()
        alert.messageText = "确认备份并升级项目数据库"
        alert.informativeText = "workLog 会先备份所选项目，再升级数据库。旧版客户端可能无法打开升级后的数据库。"
        alert.addButton(withTitle: "备份并升级").keyEquivalent = ""
        alert.addButton(withTitle: "取消").keyEquivalent = "\u{1b}"
        let details = NSTextView.scrollableTextView()
        details.frame = NSRect(x: 0, y: 0, width: 510, height: 120)
        configureDetail(details)
        (details.documentView as? NSTextView)?.string = project.detail
        alert.accessoryView = details
        alert.beginSheetModal(for: window) { response in
            guard self.request == token else { return }
            if response == .alertFirstButtonReturn {
                self.upgradeProject(project, token: token)
            } else {
                self.request = nil
                self.notice = "已取消项目数据库升级。"
                self.render()
            }
        }
    }

    private func upgradeProject(_ project: ProjectUpgrade, token: UUID) {
        upgradingProject = true
        notice = "正在备份并升级项目数据库…"
        projectResult = nil
        render(scrollToTop: true)
        let home = detailHome
        DispatchQueue.global(qos: .userInitiated).async {
            let response: ProjectUpgradeReceipt? = try? runUpdateService(
                "worklog_update_transaction.py", project.upgradeArguments, home: home, permitsTimeout: false)
            let projects = readProjects(home)
            DispatchQueue.main.async {
                guard self.request == token else { return }
                self.upgradingProject = false
                self.request = nil
                self.notice = nil
                let result = response?.detail ?? "未收到数据库升级回执。请核对项目数据库状态及备份目录。"
                self.projectResult = "\(project.name)\n\(result)"
                self.presentProjects(projects)
                self.render(scrollToTop: true)
            }
        }
    }

    @objc private func retry() {
        guard retryButton.isEnabled, let item = selectedRetry,
              let receipt, let plan = receipt.validPlanID, !receipt.retryScope(for: item).isEmpty else { return }
        let message = item.state == "recovery_required" ? "正在恢复并重试相关安装…" : "正在重试所选安装…"
        perform(.retry(plan: plan, installationID: item.installation_id), message: message)
    }

    private func perform(_ action: TransactionAction, message: String) {
        guard let token = startRequest(message) else { return }
        let home = detailHome
        DispatchQueue.global(qos: .userInitiated).async {
            let result = try? transaction(action, home: home)
            let projects = readProjects(home)
            let status = result?.active == true ? nil : try? readStatus(home)
            DispatchQueue.main.async {
                guard self.request == token else { return }
                self.request = nil
                self.notice = result == nil ? "未收到操作回执。请刷新查看本机保存的结果。" : nil
                if let result { self.present(result) }
                if let status { self.snapshot = status }
                self.presentProjects(projects)
                self.render()
                self.readAgainWhileActive()
            }
        }
    }

    private func readPermission() {
        center.getNotificationSettings { settings in
            DispatchQueue.main.async {
                let status = settings.authorizationStatus
                self.notificationButton.isEnabled = status == .notDetermined
                switch status {
                case .notDetermined: self.notificationState.stringValue = "系统通知尚未授权。"
                case .denied: self.notificationState.stringValue = "系统通知已被拒绝。可在系统设置的「通知」中更改。"
                case .authorized, .provisional:
                    self.notificationState.stringValue = Self.canPresent(settings) ? "系统通知已授权。"
                        : "系统通知的提醒与通知中心均已关闭。可在系统设置的「通知」中更改。"
                @unknown default: self.notificationState.stringValue = "无法确认系统通知权限。"
                }
            }
        }
    }

    @objc private func requestPermission() {
        notificationButton.isEnabled = false
        center.requestAuthorization(options: [.alert, .sound]) { _, error in
            if error == nil {
                self.readPermission()
            } else {
                DispatchQueue.main.async {
                    self.notificationState.stringValue = "无法请求系统通知权限。"
                    self.notificationButton.isEnabled = true
                }
            }
        }
    }

    private static func canPresent(_ settings: UNNotificationSettings) -> Bool {
        (settings.authorizationStatus == .authorized || settings.authorizationStatus == .provisional)
            && (settings.alertSetting == .enabled || settings.notificationCenterSetting == .enabled)
    }

    private func notify(_ job: NotificationJob) {
        let receipt = job.home.appendingPathComponent(
            ".local/share/worklog/update-notifications/\(job.receiptDirectory)/receipt"
        )
        func finish(_ state: String) {
            try? Data(state.utf8).write(to: receipt, options: .atomic)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                if self.window == nil { NSApp.terminate(nil) }
            }
        }
        center.getPendingNotificationRequests { pending in
            self.center.getDeliveredNotifications { delivered in
                if pending.contains(where: { $0.identifier == job.identifier })
                    || delivered.contains(where: { $0.request.identifier == job.identifier }) {
                    finish("submitted")
                    return
                }
                self.center.getNotificationSettings { settings in
                    guard Self.canPresent(settings) else {
                        finish("permission_required")
                        return
                    }
                    // A launcher that already timed out has removed the request directory.
                    guard FileManager.default.fileExists(atPath: receipt.deletingLastPathComponent().path) else {
                        finish("unavailable")
                        return
                    }
                    let content = UNMutableNotificationContent()
                    content.title = "workLog 有更新"
                    content.body = "\(job.count) 个 workLog 安装有可用新版。点击查看更新详情。"
                    content.categoryIdentifier = category
                    content.userInfo = ["home": job.home.path]
                    content.sound = .default
                    let notification = UNNotificationRequest(identifier: job.identifier, content: content, trigger: nil)
                    self.center.add(notification) { error in
                        finish(error == nil ? "submitted" : "unavailable")
                    }
                }
            }
        }
    }

    func applicationWillFinishLaunching(_ notification: Notification) {
        center.delegate = self
        center.setNotificationCategories([UNNotificationCategory(identifier: category, actions: [],
                                                                  intentIdentifiers: [], options: [])])
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let arguments = Array(CommandLine.arguments.dropFirst())
        if arguments.first == "--notify" {
            guard let job = NotificationJob(arguments) else {
                NSApp.terminate(nil)
                return
            }
            detailHome = job.home
            notify(job)
        } else {
            if arguments.count == 2, arguments[0] == "--detail-home" {
                detailHome = accountHome(arguments[1])
            }
            showDetail()
        }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        showDetail()
        return false
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { !upgradingProject }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        if response.notification.request.content.categoryIdentifier == category
            && response.actionIdentifier == UNNotificationDefaultActionIdentifier {
            DispatchQueue.main.async {
                if let supplied = response.notification.request.content.userInfo["home"] as? String,
                   let home = accountHome(supplied), home != self.detailHome {
                    self.detailHome = home
                    self.request = nil
                    self.receipt = nil
                    self.snapshot = nil
                    self.retryPicker.removeAllItems()
                }
                self.showDetail()
                completionHandler()
            }
        } else {
            completionHandler()
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .list, .sound])
    }
}

let arguments = Array(CommandLine.arguments.dropFirst())
switch arguments {
case ["--describe-status"]:
    let data = FileHandle.standardInput.readDataToEndOfFile()
    print(try JSONDecoder().decode(UpdateSnapshot.self, from: data).detail)
case ["--describe-transaction"]:
    let data = FileHandle.standardInput.readDataToEndOfFile()
    let result = try JSONDecoder().decode(UpdateTransaction.self, from: data)
    if result.confirmablePlan != nil { print(result.previewDetail) }
    else {
        let scopes = result.items.compactMap { result.retryDetail(for: $0) }
        print(([result.status, result.detail] + scopes).joined(separator: "\n\n"))
    }
default:
    if arguments.first == "--read-status", arguments.count == 2 {
        guard let snapshot = try? readStatus(accountHome(arguments[1])) else { exit(1) }
        print(snapshot.detail)
        exit(0)
    }
    if arguments.first == "--read-transaction", arguments.count == 2 {
        guard let result = try? transaction(.status, home: accountHome(arguments[1])) else { exit(1) }
        print(result.status)
        if !result.items.isEmpty { print(result.detail) }
        exit(0)
    }
    if arguments.first == "--validate-notify" {
        guard let job = NotificationJob(Array(arguments.dropFirst())) else { exit(1) }
        print(job.identifier)
        exit(0)
    }
    let app = NSApplication.shared
    let delegate = UpdateDetailApp()
    app.delegate = delegate
    app.run()
}
