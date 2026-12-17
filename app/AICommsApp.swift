import AppKit
import SwiftUI
import Foundation
import UniformTypeIdentifiers
import UserNotifications

// MARK: - Models (v2.3)

struct GlobalBudget: Codable {
    var daily_limit_cny: Double
    var monthly_limit_cny: Double
    var default_model_limit_cny: Double
    var default_stage_limit_cny: Double
    var warn_pct: Int
    var hard_stop_on_limit: Bool
    var notify_hub_port: Int
}

struct AgentUsage: Codable {
    var daily_cost_cny: Double
    var daily_calls: Int
    var daily_prompt_tokens: Int
    var daily_completion_tokens: Int
    var monthly_cost_cny: Double
    var monthly_calls: Int
    var total_cost_cny: Double
    var total_calls: Int
    var avg_cost_cny: Double
    var avg_latency_ms: Int
    var success_rate_pct: Double
}

struct AgentItem: Codable, Identifiable {
    var id: String
    var display_name: String
    var provider: String
    var transport: String
    var enabled: Bool
    var base_url: String
    var model: String
    var api_key_env: String
    var has_key: Bool
    var masked_key: String
    var price_in_per_1m_cny: Double
    var price_out_per_1m_cny: Double
    var usage_limit_cny: Double
    var effective_limit_cny: Double
    var daily_limit_cny: Double
    var monthly_limit_cny: Double
    var warn_pct: Int
    var hard_stop: Bool
    var fallback_agent_id: String
    var max_tokens: Int
    var timeout_sec: Int
    var system_prompt: String
    var app_name: String
    var usage: AgentUsage
}

struct PresetModel: Codable, Identifiable {
    var id: String
    var label: String
    var price_in: Double
    var price_out: Double
}

struct ProviderPreset: Codable, Identifiable {
    var id: String
    var name: String
    var base_url: String
    var models: [PresetModel]
}

struct DaySpend: Codable, Identifiable {
    var id: String { day }
    var day: String
    var label: String
    var cost_cny: Double
    var calls: Int
}

struct UsageRecord: Codable, Identifiable {
    var id: Int
    var created_at: String
    var agent_id: String
    var model: String
    var stage: String
    var round: Int
    var prompt_tokens: Int
    var completion_tokens: Int
    var total_tokens: Int
    var est_cost_cny: Double
    var actual_cost_cny: Double
    var is_estimated: Int
    var status: String
    var latency_ms: Int
    var note: String
}

struct UsageSummary: Codable {
    var day: String
    var month: String
    var global_daily_cost_cny: Double
    var global_daily_tokens: Int
    var global_daily_calls: Int
    var global_monthly_cost_cny: Double
    var global_monthly_tokens: Int
    var global_monthly_calls: Int
    var global_total_cost_cny: Double
    var global_total_tokens: Int
    var global_total_calls: Int
    var last_7_days: [DaySpend]
    var recent: [UsageRecord]
}

struct RelayDoc: Codable, Identifiable {
    var id: String { path }
    var name: String
    var path: String
    var size_kb: Double
}

struct RelayTrigger: Codable {
    var event_id: String?
    var timestamp: String?
    var target: String?
    var stage: String?
    var phase: String?
    var round: Int?
    var status: String?
    var doc_path: String?
    var summary: String?
}

struct RelayStateInfo: Codable {
    var active_dir: String
    var is_legacy_dir: Bool
    var paused: Bool
    var mode: String
    var stage_spent_cny: Double
    var trigger: RelayTrigger
    var recent_docs: [RelayDoc]
}

struct NotifyHubInfo: Codable {
    var online: Bool
    var pending_todos: Int
    var unread_replies: Int
    var sent_today: Int
}

struct BarkInfo: Codable {
    var enabled: Bool
    var server: String
    var has_key: Bool
    var masked_key: String
    var group: String
    var sound: String
    var level: String
}

struct IMessageInfo: Codable {
    var enabled: Bool
    var recipient: String
    var read_enabled: Bool
    var permission_ok: Bool
}

struct NotifyRoutingInfo: Codable {
    var info_channel: String
    var warn_channel: String
    var urgent_channel: String
    var quiet_enabled: Bool
    var quiet_start: String
    var quiet_end: String
    var merge_window_min: Int
    var daily_cap: Int
}

struct TimelineItem: Codable, Identifiable {
    var id: String { uid }
    var uid: String
    var raw_id: Int
    var direction: String
    var peer: String
    var channel: String
    var severity: String
    var kind: String?
    var title: String
    var body: String
    var created_at: String
    var status_label: String
    var pending: Bool
}

struct NotifySnapshot: Codable {
    var bark: BarkInfo
    var imessage: IMessageInfo
    var routing: NotifyRoutingInfo
    var pending_count: Int
    var timeline: [TimelineItem]
}

struct HarnessInfo: Codable {
    var type: String
    var enabled: Bool
    var mode: String
    var workspace: String
    var proxy_port: Int
    var proxy_url: String
    var installed: Bool
    var version: String
}

struct StewardConfig: Codable {
    var enabled: Bool
    var model_agent_id: String
    var system_prompt: String
    var group_system_prompt: String?
    var proxy_forward_enabled: Bool
    var auto_reply_enabled: Bool
    var sync_app_to_imessage: Bool
    var auto_memory_enabled: Bool?
    var recent_forward_window: Int
    var chat_reset_at: String
}

struct StewardChatItem: Codable, Identifiable {
    var id: Int
    var created_at: String
    var role: String
    var channel: String
    var text: String
    var media_paths: [String]
    var action_type: String
    var action_target: String
    var action_detail: String
    var status: String
}

struct StewardForwardItem: Codable, Identifiable {
    var id: Int
    var created_at: String
    var source: String
    var title: String
    var body: String
    var media_paths: [String]
    var task_id: String
    var approval_id: String
    var msg_id: Int?
    var status: String
}

struct StewardMemoryItem: Codable, Identifiable {
    var id: Int
    var created_at: String
    var updated_at: String
    var scope: String?
    var category: String
    var memory_key: String
    var content: String
    var source_channel: String
    var active: Int
}

struct StewardSnapshot: Codable {
    var config: StewardConfig
    var chats: [StewardChatItem]
    var group_chats: [StewardChatItem]?
    var forwards: [StewardForwardItem]
    var memories: [StewardMemoryItem]?
    var group_memories: [StewardMemoryItem]?
}

struct StateSnapshot: Codable {
    var ok: Bool
    var global_budget: GlobalBudget
    var usage: UsageSummary
    var agents: [AgentItem]
    var presets: [ProviderPreset]
    var relay: RelayStateInfo
    var notify_hub: NotifyHubInfo
    var notify: NotifySnapshot
    var harness: HarnessInfo?
    var steward: StewardSnapshot?
}

struct EstimateDetail: Codable {
    var est_prompt_tokens: Int
    var est_max_completion_tokens: Int
    var price_in_per_1m_cny: Double
    var price_out_per_1m_cny: Double
    var single_typical_cny: Double
    var single_worst_cny: Double
    var rounds: Int
    var total_typical_cny: Double
    var total_worst_cny: Double
}

struct EstimateResponse: Codable {
    var ok: Bool
    var estimate: EstimateDetail?
    var error: String?
}

struct TestResponse: Codable {
    var ok: Bool
    var latency_ms: Int?
    var reply: String?
    var detail: String?
    var error: String?
}

struct TaskSummaryInfo: Codable {
    var total: Int
    var by_status: [String: Int]
    var pending_approvals: Int
}

struct TaskSummaryResponse: Codable {
    var ok: Bool
    var summary: TaskSummaryInfo?
}

struct TaskItem: Codable, Identifiable {
    var id: String
    var title: String
    var description: String
    var role: String
    var assignee: String
    var priority: Int
    var status: String
    var require_approval: Bool
    var max_attempts: Int
    var attempt: Int
    var result: String?
    var error: String?
    var dependencies: [String]?
    var dependents: [String]?
    var created_at: String
    var updated_at: String
}

struct TasksResponse: Codable {
    var ok: Bool
    var tasks: [TaskItem]?
}

struct TaskCreateResponse: Codable {
    var ok: Bool
    var task: TaskItem?
}

struct ApprovalItem: Codable, Identifiable {
    var id: String
    var task_id: String
    var status: String
    var note: String
    var created_at: String
    var decided_at: String?
}

struct ApprovalsResponse: Codable {
    var ok: Bool
    var approvals: [ApprovalItem]?
}

struct TaskArtifactItem: Codable, Identifiable {
    var id: String
    var task_id: String
    var path: String
    var kind: String
    var created_at: String
}

struct TaskArtifactsResponse: Codable {
    var ok: Bool
    var artifacts: [TaskArtifactItem]?
}

struct TaskEventItem: Codable, Identifiable {
    var id: Int
    var task_id: String
    var event_type: String
    var from_status: String?
    var to_status: String?
    var created_at: String
}

struct TaskEventsResponse: Codable {
    var ok: Bool
    var events: [TaskEventItem]?
}

struct ScheduleItem: Codable, Identifiable {
    var id: String
    var name: String
    var trigger_type: String
    var cron_expr: String
    var interval_seconds: Int
    var task_title: String
    var prompt: String
    var role: String
    var assignee: String
    var workflow_template: String?
    var require_approval: Bool
    var enabled: Bool
    var last_run_at: String?
    var next_run_at: String?
    var last_task_id: String?
}

struct SchedulesResponse: Codable {
    var ok: Bool
    var available: Bool?
    var schedules: [ScheduleItem]?
}

// MARK: - Appearance Mode (System / Light / Dark)

enum AppearanceMode: String, CaseIterable, Identifiable {
    case system = "system"
    case light  = "light"
    case dark   = "dark"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .system: return "自动"
        case .light:  return "日间"
        case .dark:   return "夜间"
        }
    }

    var icon: String {
        switch self {
        case .system: return "circle.lefthalf.filled"
        case .light:  return "sun.max.fill"
        case .dark:   return "moon.fill"
        }
    }

    var colorScheme: ColorScheme? {
        switch self {
        case .system: return nil
        case .light:  return .light
        case .dark:   return .dark
        }
    }

    var nsAppearance: NSAppearance? {
        switch self {
        case .system: return nil
        case .light:  return NSAppearance(named: .aqua)
        case .dark:   return NSAppearance(named: .darkAqua)
        }
    }
}

// MARK: - macOS 26+ Native Liquid Glass & Calm Grouped Inset System

enum Theme {
    private static func dynamic(light: NSColor, dark: NSColor) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            return isDark ? dark : light
        })
    }

    // Calm matte canvas matching Apple macOS 26/27 Settings & native apps
    static let canvasBg = dynamic(
        light: NSColor(calibratedRed: 0.961, green: 0.965, blue: 0.973, alpha: 1.0), // #F5F6F8
        dark:  NSColor(calibratedRed: 0.090, green: 0.090, blue: 0.098, alpha: 1.0)  // #171719
    )
    static let sidebarBg = dynamic(
        light: NSColor(calibratedRed: 0.945, green: 0.949, blue: 0.957, alpha: 1.0), // #F1F2F4
        dark:  NSColor(calibratedRed: 0.129, green: 0.129, blue: 0.137, alpha: 1.0)  // #212123
    )
    static let cardBg = dynamic(
        light: NSColor(calibratedRed: 1.000, green: 1.000, blue: 1.000, alpha: 1.0), // #FFFFFF
        dark:  NSColor(calibratedRed: 0.145, green: 0.145, blue: 0.153, alpha: 1.0)  // #252527
    )
    static let cardElevated = dynamic(
        light: NSColor(calibratedRed: 0.941, green: 0.949, blue: 0.961, alpha: 1.0), // #F0F2F5
        dark:  NSColor(calibratedRed: 0.188, green: 0.188, blue: 0.200, alpha: 1.0)  // #303033
    )
    static let hairline = dynamic(
        light: NSColor(calibratedRed: 0.0, green: 0.0, blue: 0.0, alpha: 0.065),
        dark:  NSColor(calibratedRed: 1.0, green: 1.0, blue: 1.0, alpha: 0.075)
    )
    static let textPrimary = dynamic(
        light: NSColor(calibratedRed: 0.075, green: 0.090, blue: 0.118, alpha: 1.0), // #13171E
        dark:  NSColor(calibratedRed: 0.945, green: 0.949, blue: 0.961, alpha: 1.0)  // #F1F2F5
    )
    static let textSecondary = dynamic(
        light: NSColor(calibratedRed: 0.420, green: 0.451, blue: 0.502, alpha: 1.0), // #6B7380
        dark:  NSColor(calibratedRed: 0.569, green: 0.584, blue: 0.616, alpha: 1.0)  // #91959D
    )

    static let accent = dynamic(
        light: NSColor(calibratedRed: 0.039, green: 0.451, blue: 0.969, alpha: 1.0), // Apple Blue #0A73F7
        dark:  NSColor(calibratedRed: 0.196, green: 0.541, blue: 1.000, alpha: 1.0)  // #328AFF
    )
    static let positive = dynamic(
        light: NSColor(calibratedRed: 0.118, green: 0.659, blue: 0.345, alpha: 1.0),
        dark:  NSColor(calibratedRed: 0.204, green: 0.827, blue: 0.451, alpha: 1.0)
    )
    static let warning = dynamic(
        light: NSColor(calibratedRed: 0.882, green: 0.510, blue: 0.059, alpha: 1.0),
        dark:  NSColor(calibratedRed: 0.980, green: 0.667, blue: 0.149, alpha: 1.0)
    )
    static let danger = dynamic(
        light: NSColor(calibratedRed: 0.878, green: 0.204, blue: 0.204, alpha: 1.0),
        dark:  NSColor(calibratedRed: 1.000, green: 0.388, blue: 0.388, alpha: 1.0)
    )
}

// Plush 20pt continuous rounded grouped card (never glass — strictly content layer per WWDC25 HIG)
struct PlushCardModifier: ViewModifier {
    var cornerRadius: CGFloat = 20
    var padding: CGFloat = 18

    func body(content: Content) -> some View {
        content
            .padding(padding)
            .background(Theme.cardBg)
            .clipShape(RoundedRectangle(cornerRadius: cornerRadius, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                    .strokeBorder(Theme.hairline, lineWidth: 0.75)
            )
    }
}

// Real macOS 26+ Native Liquid Glass Capsule (strictly for floating controls & chrome)
struct NativeGlassCapsuleModifier: ViewModifier {
    var interactive: Bool = true
    var tintColor: Color? = nil

    func body(content: Content) -> some View {
        if #available(macOS 26.0, *) {
            if let t = tintColor {
                content.glassEffect(
                    interactive ? .regular.tint(t).interactive() : .regular.tint(t),
                    in: .capsule
                )
            } else {
                content.glassEffect(
                    interactive ? .regular.interactive() : .regular,
                    in: .capsule
                )
            }
        } else {
            content
                .background(tintColor ?? Color.clear)
                .background(.regularMaterial)
                .clipShape(Capsule())
                .overlay(Capsule().strokeBorder(Theme.hairline, lineWidth: 0.75))
        }
    }
}

struct NativeGlassRoundedModifier: ViewModifier {
    var radius: CGFloat = 22
    var interactive: Bool = false

    func body(content: Content) -> some View {
        if #available(macOS 26.0, *) {
            content.glassEffect(
                interactive ? .regular.interactive() : .regular,
                in: RoundedRectangle(cornerRadius: radius, style: .continuous)
            )
        } else {
            content
                .background(.regularMaterial)
                .clipShape(RoundedRectangle(cornerRadius: radius, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: radius, style: .continuous)
                        .strokeBorder(Theme.hairline, lineWidth: 0.75)
                )
        }
    }
}

struct NativeGlassGroup<Content: View>: View {
    var spacing: CGFloat = 10
    @ViewBuilder var content: () -> Content

    var body: some View {
        if #available(macOS 26.0, *) {
            GlassEffectContainer(spacing: spacing) {
                content()
            }
        } else {
            content()
        }
    }
}

extension View {
    func plushCard(cornerRadius: CGFloat = 20, padding: CGFloat = 18) -> some View {
        modifier(PlushCardModifier(cornerRadius: cornerRadius, padding: padding))
    }

    func nativeGlassCapsule(interactive: Bool = true, tint: Color? = nil) -> some View {
        modifier(NativeGlassCapsuleModifier(interactive: interactive, tintColor: tint))
    }

    func nativeGlassRounded(radius: CGFloat = 22, interactive: Bool = false) -> some View {
        modifier(NativeGlassRoundedModifier(radius: radius, interactive: interactive))
    }
}

// MARK: - Scheme C Vector Menu Bar & Dock Icons "( · · )"

func makeSchemeCMenuBarIcon(breath: CGFloat = 0.0) -> NSImage {
    let b = max(0, min(1, breath))
    let size = NSSize(width: 24, height: 18)
    let img = NSImage(size: size, flipped: false) { _ in
        NSColor.black.setStroke()
        NSColor.black.setFill()

        let dxL = -1.35 * b
        let ctrlDxL = -1.85 * b
        let leftArc = NSBezierPath()
        leftArc.lineWidth = 2.0
        leftArc.lineCapStyle = .round
        leftArc.move(to: NSPoint(x: 7.4 + dxL, y: 14.2))
        leftArc.curve(to: NSPoint(x: 7.4 + dxL, y: 3.8),
                      controlPoint1: NSPoint(x: 4.0 + ctrlDxL, y: 11.4),
                      controlPoint2: NSPoint(x: 4.0 + ctrlDxL, y: 6.6))
        leftArc.stroke()

        let dxR = 1.35 * b
        let ctrlDxR = 1.85 * b
        let rightArc = NSBezierPath()
        rightArc.lineWidth = 2.0
        rightArc.lineCapStyle = .round
        rightArc.move(to: NSPoint(x: 16.6 + dxR, y: 14.2))
        rightArc.curve(to: NSPoint(x: 16.6 + dxR, y: 3.8),
                       controlPoint1: NSPoint(x: 20.0 + ctrlDxR, y: 11.4),
                       controlPoint2: NSPoint(x: 20.0 + ctrlDxR, y: 6.6))
        rightArc.stroke()

        let dotOffset = 0.42 * b
        let dotSize = 2.55 + 0.22 * b
        let rDelta = (dotSize - 2.55) * 0.5
        NSBezierPath(ovalIn: NSRect(x: 8.7 - dotOffset - rDelta, y: 6.8 - rDelta, width: dotSize, height: dotSize)).fill()
        NSBezierPath(ovalIn: NSRect(x: 12.7 + dotOffset - rDelta, y: 9.0 - rDelta, width: dotSize, height: dotSize)).fill()
        return true
    }
    img.isTemplate = true
    return img
}

func makeSchemeCDockIcon(breath: CGFloat = 0.0) -> NSImage {
    let b = max(0, min(1, breath))
    let size = NSSize(width: 128, height: 128)
    let img = NSImage(size: size, flipped: false) { _ in
        let cardRect = NSRect(x: 12, y: 12, width: 104, height: 104)
        let cardPath = NSBezierPath(roundedRect: cardRect, xRadius: 23.5, yRadius: 23.5)
        NSColor(srgbRed: 234/255.0, green: 231/255.0, blue: 223/255.0, alpha: 1.0).setFill()
        cardPath.fill()

        NSColor(white: 0.0, alpha: 0.06).setStroke()
        cardPath.lineWidth = 1.0
        cardPath.stroke()

        let leftColor = NSColor(srgbRed: 63/255.0, green: 79/255.0, blue: 95/255.0, alpha: 1.0)
        let rightColor = NSColor(srgbRed: 113/255.0, green: 134/255.0, blue: 121/255.0, alpha: 1.0)

        let dxL = -4.8 * b
        let ctrlDxL = -6.8 * b
        leftColor.setStroke()
        leftColor.setFill()
        let leftArc = NSBezierPath()
        leftArc.lineWidth = 7.4
        leftArc.lineCapStyle = .round
        leftArc.move(to: NSPoint(x: 41.0 + dxL, y: 90.0))
        leftArc.curve(to: NSPoint(x: 41.0 + dxL, y: 38.0),
                      controlPoint1: NSPoint(x: 24.5 + ctrlDxL, y: 74.0),
                      controlPoint2: NSPoint(x: 24.5 + ctrlDxL, y: 54.0))
        leftArc.stroke()

        let dotOffset = 1.7 * b
        let dotSize = 9.2 + 0.9 * b
        let rDelta = (dotSize - 9.2) * 0.5
        NSBezierPath(ovalIn: NSRect(x: 50.0 - dotOffset - rDelta, y: 54.5 - rDelta, width: dotSize, height: dotSize)).fill()

        let dxR = 4.8 * b
        let ctrlDxR = 6.8 * b
        rightColor.setStroke()
        rightColor.setFill()
        let rightArc = NSBezierPath()
        rightArc.lineWidth = 7.4
        rightArc.lineCapStyle = .round
        rightArc.move(to: NSPoint(x: 87.0 + dxR, y: 90.0))
        rightArc.curve(to: NSPoint(x: 87.0 + dxR, y: 38.0),
                       controlPoint1: NSPoint(x: 103.5 + ctrlDxR, y: 74.0),
                       controlPoint2: NSPoint(x: 103.5 + ctrlDxR, y: 54.0))
        rightArc.stroke()

        NSBezierPath(ovalIn: NSRect(x: 68.8 + dotOffset - rDelta, y: 65.5 - rDelta, width: dotSize, height: dotSize)).fill()
        return true
    }
    img.isTemplate = false
    return img
}

// MARK: - Navigation Tabs

enum SidebarTab: String, CaseIterable, Identifiable {
    case overview  = "首页总览"
    case apis      = "API 与密钥"
    case relay     = "接力状态"
    case tasks     = "任务中心"
    case notify    = "消息与通知"
    case steward   = "助手"
    case estimator = "预估与账本"

    var id: String { rawValue }
    var icon: String {
        switch self {
        case .overview:  return "square.grid.2x2"
        case .apis:      return "key.horizontal"
        case .relay:     return "arrow.left.arrow.right"
        case .tasks:     return "checklist"
        case .notify:    return "bubble.left.and.bubble.right"
        case .steward:   return "message.badge.waveform"
        case .estimator: return "chart.bar"
        }
    }
}

// MARK: - Unified Observable Store (Zero SwiftUIMacros dependency)

final class CommsStore: ObservableObject {
    static let shared = CommsStore()

    @Published var snapshot: StateSnapshot?
    @Published var toast: String = ""
    @Published var selectedTab: SidebarTab = .overview
    @Published var appearance: AppearanceMode = .system

    // Overview Budget Controls & Per-Model Alert Sliders
    @Published var defaultModelLimitText: String = "50"
    @Published var chartMetric: String = "cost"
    @Published var apiSortMode: String = UserDefaults.standard.string(forKey: "aicomms_api_sort") ?? "cost"
    @Published var apiCustomOrder: [String] = UserDefaults.standard.stringArray(forKey: "aicomms_api_order") ?? []
    @Published var draggingApiId: String? = nil
    @Published var editingLimitAgentId: String? = nil
    @Published var customLimitInput: String = ""
    @Published var lastUpdatedLabel: String = "刚刚"

    @Published var dailyLimitVal: Double = 20.0
    @Published var dailyLimitText: String = "20"
    @Published var monthlyLimitVal: Double = 300.0
    @Published var monthlyLimitText: String = "300"
    @Published var stageLimitVal: Double = 5.0
    @Published var stageLimitText: String = "5"
    @Published var warnPct: Double = 80
    @Published var warnPctText: String = "80"
    @Published var hardStop: Bool = true
    private var budgetSynced: Bool = false

    // Simplified 3-Step API Editor Sheet State
    @Published var showEditor: Bool = false
    @Published var editingExisting: AgentItem? = nil
    @Published var testingId: String = ""

    @Published var edProvider: String = "deepseek"
    @Published var edId: String = ""
    @Published var edDisplayName: String = ""
    @Published var edBaseUrl: String = ""
    @Published var edModel: String = ""
    @Published var edApiKey: String = ""
    @Published var edShowKey: Bool = false
    @Published var edDailyLimitVal: Double = 10.0
    @Published var edDailyLimitText: String = "10"
    @Published var edTestingInline: Bool = false
    @Published var edInlineTestOk: Bool? = nil
    @Published var edInlineTestMsg: String = ""

    @Published var edShowAdvanced: Bool = false
    @Published var edPriceIn: String = "4.0"
    @Published var edPriceOut: String = "16.0"
    @Published var edMonthlyLimit: String = "150"
    @Published var edWarnPct: String = "80"
    @Published var edMaxTokens: String = "4096"
    @Published var edFallbackId: String = ""
    @Published var edHardStop: Bool = true
    @Published var edEnabled: Bool = true
    @Published var edSystemPrompt: String = ""

    // Notify Center State
    @Published var notifySubTab: String = "timeline" // "timeline" | "settings"
    @Published var notifyFilter: String = "all"      // "all" | "in" | "out" | "pending"
    @Published var composeTarget: String = "desktop_a"
    @Published var composeText: String = ""
    @Published var pendingChatTarget: String? = nil
    @Published var pendingChatText: String? = nil
    @Published var isSendingChat: Bool = false
    @Published var testingNotifyChannel: String = ""
    @Published var showClearNotifyConfirm: Bool = false

    @Published var barkEnabled: Bool = false
    @Published var barkServer: String = "https" + "://api.day.app"
    @Published var barkKeyInput: String = ""
    @Published var barkShowKey: Bool = false
    @Published var barkGroup: String = "AIComms"
    @Published var barkSound: String = "alarm"

    @Published var imessageEnabled: Bool = false
    @Published var imessageRecipient: String = ""
    @Published var imessageReadEnabled: Bool = false

    @Published var routeInfo: String = "record"
    @Published var routeWarn: String = "bark"
    @Published var routeUrgent: String = "bark+imessage"
    @Published var quietEnabled: Bool = true
    @Published var quietStart: String = "23:00"
    @Published var quietEnd: String = "08:00"
    @Published var mergeWindowMin: String = "5"
    @Published var notifyDailyCap: String = "40"
    private var notifySynced: Bool = false

    // OpenCode Harness State
    @Published var harnessEnabled: Bool = false
    @Published var harnessMode: String = "plan"
    @Published var harnessWorkspace: String = "~"
    private var harnessSynced: Bool = false

    // Tasks & Approvals State
    @Published var taskSummary: TaskSummaryInfo?
    @Published var tasks: [TaskItem] = []
    @Published var approvals: [ApprovalItem] = []
    @Published var taskFilter: String = "all" // all | active | waiting_approval | succeeded | failed
    @Published var showNewTaskForm: Bool = false
    @Published var newTaskTitle: String = ""
    @Published var newTaskPrompt: String = ""
    @Published var newTaskTarget: String = "role:preprocess_primary"
    @Published var newTaskRequireApproval: Bool = false
    @Published var taskSearchText: String = ""
    @Published var newTaskDependencyIds: Set<String> = []
    @Published var showWorkflowSheet: Bool = false
    @Published var workflowTopic: String = ""
    @Published var workflowTemplateId: String = "fanin_audit"
    @Published var workflowFinalApproval: Bool = false
    @Published var approvalNotes: [String: String] = [:]
    @Published var selectedTask: TaskItem? = nil
    @Published var selectedTaskArtifacts: [TaskArtifactItem] = []
    @Published var selectedTaskEvents: [TaskEventItem] = []
    @Published var loadingTaskDetail: Bool = false
    @Published var schedules: [ScheduleItem] = []
    @Published var schedulerAvailable: Bool = true
    @Published var showNewScheduleSheet: Bool = false
    @Published var editingScheduleId: String? = nil
    @Published var newSchedName: String = ""
    @Published var newSchedFreqMode: String = "workdays" // daily | workdays | weekly | interval
    @Published var newSchedTime: Date = Calendar.current.date(bySettingHour: 8, minute: 30, second: 0, of: Date()) ?? Date()
    @Published var newSchedWeekdays: Set<Int> = [1] // 1=Mon..6=Sat, 0=Sun
    @Published var newSchedIntervalMinutes: Int = 60
    @Published var newSchedPrompt: String = ""
    @Published var newSchedTarget: String = "role:preprocess_primary"
    @Published var newSchedWorkflowTemplate: String = ""
    @Published var newSchedRequireApproval: Bool = false

    // iMessage Steward State
    @Published var stewardEnabled: Bool = true
    @Published var stewardModelId: String = "bailian_qwen"
    @Published var stewardPrompt: String = ""
    @Published var stewardGroupPrompt: String = ""
    @Published var stewardProxyForward: Bool = true
    @Published var stewardAutoReply: Bool = true
    @Published var stewardSyncToIMessage: Bool = false
    @Published var stewardAutoMemory: Bool = true
    @Published var stewardInputText: String = ""
    @Published var stewardPendingMediaPaths: [String] = []
    @Published var stewardIsSending: Bool = false
    @Published var stewardShowConfig: Bool = false
    @Published var stewardShowMemories: Bool = false
    @Published var stewardMemoryScope: String = "owner"
    @Published var stewardNewMemoryText: String = ""
    @Published var stewardNewMemoryCategory: String = "preference"
    @Published var stewardShowClearConfirm: Bool = false
    @Published var stewardAwaitingReplyUntil: Date? = nil
    private var stewardSynced: Bool = false
    private var lastKnownStewardMaxId: Int = 0
    private var stewardFastPollTimer: Timer?

    // Estimator State
    @Published var estAgentId: String = ""
    @Published var estCharsText: String = "12000"
    @Published var estRoundsText: String = "3"
    @Published var estResult: EstimateDetail?

    var baseEndpoint = "http" + "://127.0.0.1:8722"
    private var timer: Timer?
    private var fastPollTimer: Timer?
    private var awaitingReplyUntil: Date? = nil
    private var lastKnownReplyMaxId: Int = 0
    private var hasSeededApprovals: Bool = false
    private var hasSeededFailedTasks: Bool = false
    private var hasSeededReplies: Bool = false
    private var notifiedApprovalIds: Set<String> = []
    private var notifiedFailedTaskIds: Set<String> = []
    private var lastNotifiedReplyId: Int = 0

    init() {
        if let saved = UserDefaults.standard.string(forKey: "aicomms_appearance"),
           let mode = AppearanceMode(rawValue: saved) {
            appearance = mode
        }
        applyAppearance(appearance)
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 8.0, repeats: true) { [weak self] _ in
            self?.refresh()
        }
    }

    func setAppearance(_ mode: AppearanceMode) {
        appearance = mode
        UserDefaults.standard.set(mode.rawValue, forKey: "aicomms_appearance")
        applyAppearance(mode)
    }

    func applyAppearance(_ mode: AppearanceMode) {
        DispatchQueue.main.async {
            NSApp.appearance = mode.nsAppearance
            AppDelegate.shared?.applyAppearance(mode)
        }
    }

    func showToast(_ msg: String) {
        DispatchQueue.main.async { self.toast = msg }
        DispatchQueue.main.asyncAfter(deadline: .now() + 3.0) {
            if self.toast == msg { self.toast = "" }
        }
    }

    func refresh() {
        if let until = awaitingReplyUntil, Date() > until {
            stopFastPoll()
        }
        if let until = stewardAwaitingReplyUntil, Date() > until {
            stopStewardFastPoll()
        }
        refreshTasks()
        guard let url = URL(string: "\(baseEndpoint)/api/state") else { return }
        URLSession.shared.dataTask(with: url) { data, _, _ in
            guard let data = data else { return }
            if let snap = try? JSONDecoder().decode(StateSnapshot.self, from: data) {
                DispatchQueue.main.async {
                    self.snapshot = snap
                    let fmt = DateFormatter()
                    fmt.dateFormat = "HH:mm"
                    self.lastUpdatedLabel = fmt.string(from: Date())
                    if !self.budgetSynced {
                        self.defaultModelLimitText = self.formatNum(snap.global_budget.default_model_limit_cny)
                        self.setGlobalDaily(snap.global_budget.daily_limit_cny)
                        self.setGlobalMonthly(snap.global_budget.monthly_limit_cny)
                        self.setGlobalStage(snap.global_budget.default_stage_limit_cny)
                        self.setWarnPct(Double(snap.global_budget.warn_pct))
                        self.hardStop = snap.global_budget.hard_stop_on_limit
                        self.budgetSynced = true
                    }
                    if !self.notifySynced {
                        self.barkEnabled = snap.notify.bark.enabled
                        self.barkServer = snap.notify.bark.server
                        self.barkGroup = snap.notify.bark.group
                        self.barkSound = snap.notify.bark.sound
                        self.imessageEnabled = snap.notify.imessage.enabled
                        self.imessageRecipient = snap.notify.imessage.recipient
                        self.imessageReadEnabled = snap.notify.imessage.read_enabled
                        self.routeInfo = snap.notify.routing.info_channel
                        self.routeWarn = snap.notify.routing.warn_channel
                        self.routeUrgent = snap.notify.routing.urgent_channel
                        self.quietEnabled = snap.notify.routing.quiet_enabled
                        self.quietStart = snap.notify.routing.quiet_start
                        self.quietEnd = snap.notify.routing.quiet_end
                        self.mergeWindowMin = String(snap.notify.routing.merge_window_min)
                        self.notifyDailyCap = String(snap.notify.routing.daily_cap)
                        self.notifySynced = true
                    }
                    if !self.harnessSynced, let h = snap.harness {
                        self.harnessEnabled = h.enabled
                        self.harnessMode = h.mode
                        self.harnessWorkspace = h.workspace
                        self.harnessSynced = true
                    }
                    if !self.stewardSynced, let stw = snap.steward {
                        self.stewardEnabled = stw.config.enabled
                        self.stewardModelId = stw.config.model_agent_id
                        self.stewardPrompt = stw.config.system_prompt
                self.stewardGroupPrompt = stw.config.group_system_prompt ?? ""
                        self.stewardProxyForward = stw.config.proxy_forward_enabled
                        self.stewardAutoReply = stw.config.auto_reply_enabled
                        self.stewardSyncToIMessage = stw.config.sync_app_to_imessage
                        self.stewardAutoMemory = stw.config.auto_memory_enabled ?? true
                        self.stewardSynced = true
                    }
                    if !snap.agents.isEmpty && !snap.agents.contains(where: { $0.id == self.composeTarget }) {
                        self.composeTarget = snap.agents.first(where: { $0.enabled && $0.transport == "openai_api" })?.id ?? snap.agents[0].id
                    }
                    if self.estAgentId.isEmpty, let first = snap.agents.first(where: { $0.transport == "openai_api" }) {
                        self.estAgentId = first.id
                        self.runEstimate()
                    }
                    let target = self.pendingChatTarget
                    let replyMaxId = snap.notify.timeline.filter {
                        $0.direction == "in" && $0.kind == "reply" && (target == nil || $0.peer == target)
                    }.map(\.raw_id).max() ?? 0
                    if let until = self.awaitingReplyUntil {
                        if replyMaxId > self.lastKnownReplyMaxId || Date() > until {
                            self.stopFastPoll()
                        }
                    } else {
                        self.lastKnownReplyMaxId = replyMaxId
                    }
                    let stewardMaxId = snap.steward?.chats.filter { $0.role == "assistant" }.map(\.id).max() ?? 0
                    if let until = self.stewardAwaitingReplyUntil {
                        if stewardMaxId > self.lastKnownStewardMaxId || Date() > until {
                            self.stopStewardFastPoll()
                        }
                    } else {
                        self.lastKnownStewardMaxId = stewardMaxId
                    }
                    self.processReplyNotifications(snap: snap)
                    AppDelegate.shared?.updateStatusBarTitle(with: snap)
                }
            }
        }.resume()
    }

    func post(_ path: String, body: [String: Any], allowOkFalse: Bool = false, onFailure: ((String) -> Void)? = nil, completion: ((Data?) -> Void)? = nil) {
        guard let url = URL(string: "\(baseEndpoint)\(path)") else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        URLSession.shared.dataTask(with: req) { data, resp, err in
            DispatchQueue.main.async {
                let status = (resp as? HTTPURLResponse)?.statusCode ?? 0
                let jsonObj = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
                let apiError = (jsonObj?["error"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
                if err != nil || data == nil || status >= 400 {
                    let msg = (apiError?.isEmpty == false ? apiError! : nil) ?? (status >= 400 ? "请求失败（HTTP \(status)）" : "网络请求失败，请确认本地服务已启动")
                    if let onFailure = onFailure { onFailure(msg) } else { self.showToast(msg) }
                    self.refresh()
                    return
                }
                if !allowOkFalse, let ok = jsonObj?["ok"] as? Bool, !ok {
                    let msg = (apiError?.isEmpty == false ? apiError! : nil) ?? "操作未成功"
                    if let onFailure = onFailure { onFailure(msg) } else { self.showToast(msg) }
                    self.refresh()
                    return
                }
                completion?(data)
                self.refresh()
            }
        }.resume()
    }

    // MARK: Number & Budget Sync Helpers

    func formatNum(_ v: Double) -> String {
        abs(v.rounded() - v) < 0.001 ? String(format: "%.0f", v) : String(format: "%.1f", v)
    }

    func setGlobalDaily(_ v: Double) { let c = max(0, v); dailyLimitVal = min(c, 200); dailyLimitText = formatNum(c) }
    func syncGlobalDailyFromText(_ t: String) { dailyLimitText = t; if let v = Double(t), v >= 0 { dailyLimitVal = min(v, 200) } }
    func setGlobalMonthly(_ v: Double) { let c = max(0, v); monthlyLimitVal = min(c, 2000); monthlyLimitText = formatNum(c) }
    func syncGlobalMonthlyFromText(_ t: String) { monthlyLimitText = t; if let v = Double(t), v >= 0 { monthlyLimitVal = min(v, 2000) } }
    func setGlobalStage(_ v: Double) { let c = max(0, v); stageLimitVal = min(c, 50); stageLimitText = formatNum(c) }
    func syncGlobalStageFromText(_ t: String) { stageLimitText = t; if let v = Double(t), v >= 0 { stageLimitVal = min(v, 50) } }
    func setWarnPct(_ v: Double) { let c = min(99, max(50, v)); warnPct = c; warnPctText = String(format: "%.0f", c) }
    func syncWarnPctFromText(_ t: String) { warnPctText = t; if let v = Double(t), v >= 50, v <= 99 { warnPct = v } }
    func setEditorDaily(_ v: Double) {
        let c = max(0, v); edDailyLimitVal = min(c, 100); edDailyLimitText = formatNum(c)
        if editingExisting == nil { edMonthlyLimit = formatNum(c * 15.0) }
    }
    func syncEditorDailyFromText(_ t: String) { edDailyLimitText = t; if let v = Double(t), v >= 0 { edDailyLimitVal = min(v, 100) } }

    // MARK: Presets & API Editor

    func currentPresets() -> [ProviderPreset] { snapshot?.presets ?? [] }
    func selectedPreset() -> ProviderPreset? { currentPresets().first(where: { $0.id == edProvider }) }

    func applyProviderPreset(_ providerId: String) {
        edProvider = providerId; edInlineTestOk = nil; edInlineTestMsg = ""
        guard let preset = currentPresets().first(where: { $0.id == providerId }) else { return }
        if !preset.base_url.isEmpty { edBaseUrl = preset.base_url } else if providerId == "custom" { edBaseUrl = "" }
        if let first = preset.models.first {
            applyPresetModel(first, providerName: preset.name)
        } else if editingExisting == nil {
            edModel = ""; edDisplayName = "自定义 API"; edId = "custom_api_\(Int(Date().timeIntervalSince1970) % 1000)"
        }
    }

    func applyPresetModel(_ model: PresetModel, providerName: String? = nil) {
        edModel = model.id; edPriceIn = formatNum(model.price_in); edPriceOut = formatNum(model.price_out)
        edInlineTestOk = nil; edInlineTestMsg = ""
        if editingExisting == nil {
            let pName = providerName ?? selectedPreset()?.name ?? edProvider
            edDisplayName = "\(pName) · \(model.id)"
            edId = model.id.lowercased()
                .replacingOccurrences(of: "/", with: "_")
                .replacingOccurrences(of: "-", with: "_")
                .replacingOccurrences(of: ":", with: "_")
                .replacingOccurrences(of: ".", with: "_")
        }
    }

    func openEditor(for agent: AgentItem?) {
        editingExisting = agent; edApiKey = ""; edShowKey = false; edShowAdvanced = false
        edTestingInline = false; edInlineTestOk = nil; edInlineTestMsg = ""
        if let ex = agent {
            edProvider = ex.provider.isEmpty ? "custom" : ex.provider
            edId = ex.id; edDisplayName = ex.display_name; edBaseUrl = ex.base_url; edModel = ex.model
            edPriceIn = String(ex.price_in_per_1m_cny); edPriceOut = String(ex.price_out_per_1m_cny)
            setEditorDaily(ex.daily_limit_cny); edMonthlyLimit = formatNum(ex.monthly_limit_cny)
            edWarnPct = String(ex.warn_pct); edMaxTokens = String(ex.max_tokens)
            edFallbackId = ex.fallback_agent_id; edHardStop = ex.hard_stop; edEnabled = ex.enabled
            edSystemPrompt = ex.system_prompt
        } else {
            edWarnPct = "80"; edMaxTokens = "4096"; edFallbackId = ""; edHardStop = true; edEnabled = true; edSystemPrompt = ""
            setEditorDaily(10.0); applyProviderPreset("deepseek")
        }
        showEditor = true
    }

    func runInlineTest() {
        edTestingInline = true; edInlineTestOk = nil; edInlineTestMsg = "测试中..."
        var body: [String: Any] = [
            "id": edId.isEmpty ? "inline_test" : edId, "base_url": edBaseUrl, "model": edModel,
            "price_in_per_1m_cny": Double(edPriceIn) ?? 0.0, "price_out_per_1m_cny": Double(edPriceOut) ?? 0.0
        ]
        let k = edApiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        if !k.isEmpty { body["api_key"] = k } else if edProvider == "ollama" { body["api_key"] = "ollama" }
        post("/api/agent/test_inline", body: body) { data in
            self.edTestingInline = false
            if let data = data, let res = try? JSONDecoder().decode(TestResponse.self, from: data) {
                self.edInlineTestOk = res.ok
                self.edInlineTestMsg = res.ok ? "连通成功 \(res.latency_ms ?? 0)ms" : (res.error ?? "连通失败")
            } else {
                self.edInlineTestOk = false; self.edInlineTestMsg = "本地服务未响应"
            }
        }
    }

    func saveEditor() {
        let fbId = edModel.lowercased().replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "-", with: "_")
        let cleanId = (edId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? fbId : edId).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanId.isEmpty else { return }
        let dVal = Double(edDailyLimitText) ?? edDailyLimitVal
        var body: [String: Any] = [
            "id": cleanId, "display_name": edDisplayName.isEmpty ? cleanId : edDisplayName,
            "provider": edProvider, "transport": "openai_api", "base_url": edBaseUrl, "model": edModel,
            "price_in_per_1m_cny": Double(edPriceIn) ?? 2.0, "price_out_per_1m_cny": Double(edPriceOut) ?? 8.0,
            "daily_limit_cny": dVal, "monthly_limit_cny": Double(edMonthlyLimit) ?? (dVal * 15.0),
            "warn_pct": Int(edWarnPct) ?? 80, "max_tokens": Int(edMaxTokens) ?? 4096,
            "fallback_agent_id": edFallbackId, "hard_stop": edHardStop, "enabled": edEnabled,
            "system_prompt": edSystemPrompt
        ]
        let k = edApiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        if !k.isEmpty { body["api_key"] = k }
        post("/api/agent/save", body: body) { _ in
            self.showToast("已保存 \(self.edDisplayName.isEmpty ? cleanId : self.edDisplayName)")
            self.showEditor = false
        }
    }

    // MARK: Budget, Relay & Notify Actions

    func saveGlobalBudget() {
        post("/api/budget/global", body: [
            "daily_limit_cny": Double(dailyLimitText) ?? dailyLimitVal,
            "monthly_limit_cny": Double(monthlyLimitText) ?? monthlyLimitVal,
            "default_model_limit_cny": max(1.0, Double(defaultModelLimitText) ?? 50.0),
            "default_stage_limit_cny": Double(stageLimitText) ?? stageLimitVal,
            "warn_pct": Int(warnPctText) ?? Int(warnPct),
            "hard_stop_on_limit": hardStop
        ]) { _ in self.showToast("已保存额度设置") }
    }

    func saveDefaultModelLimit(_ value: Double) {
        let clamped = max(1.0, value)
        defaultModelLimitText = formatNum(clamped)
        post("/api/budget/global", body: ["default_model_limit_cny": clamped]) { _ in
            self.showToast(String(format: "默认上限已设为 ¥%.0f", clamped))
        }
    }

    func saveAgentWarnPct(_ agentId: String, pct: Int, onFailure: (() -> Void)? = nil) {
        let c = min(99, max(10, pct))
        post("/api/agent/save", body: ["id": agentId, "warn_pct": c], onFailure: { msg in
            onFailure?()
            self.showToast("保存警报线失败：\(msg)")
        }) { _ in
            self.showToast("已更新警报线至 \(c)%")
        }
    }

    func saveAgentCustomLimit(_ agentId: String, limit: Double) {
        let c = max(0.0, limit)
        editingLimitAgentId = nil
        post("/api/agent/save", body: ["id": agentId, "usage_limit_cny": c]) { _ in
            self.showToast(c > 0 ? String(format: "已设为自定义上限 ¥%.0f", c) : "已恢复跟随默认上限")
        }
    }

    func toggleAgentEnabled(_ agent: AgentItem, enabled: Bool) {
        post("/api/agent/save", body: ["id": agent.id, "enabled": enabled]) { _ in
            self.showToast(enabled ? "已启用 \(agent.display_name)" : "已停用 \(agent.display_name)")
        }
    }

    func setRelayMode(_ mode: String) {
        post("/api/relay/mode", body: ["mode": mode]) { _ in
            let label = mode == "active" ? "已恢复正常模式" : (mode == "pause_api" ? "已仅停纯 API" : "已全部暂停")
            self.showToast(label)
        }
    }

    func saveHarnessSettings() {
        let ws = harnessWorkspace.trimmingCharacters(in: .whitespacesAndNewlines)
        post("/api/harness", body: [
            "enabled": harnessEnabled,
            "mode": harnessMode,
            "workspace": ws.isEmpty ? "~" : ws
        ]) { _ in
            self.showToast("已保存 OpenCode Harness 并同步 opencode.json")
        }
    }

    func syncOpenCodeConfig() {
        post("/api/harness/sync", body: [:]) { _ in
            self.showToast("已重新生成 opencode.json")
        }
    }

    func saveNotifyConfig() {
        var body: [String: Any] = [
            "bark_enabled": barkEnabled, "bark_server": barkServer, "bark_group": barkGroup, "bark_sound": barkSound,
            "imessage_enabled": imessageEnabled, "imessage_recipient": imessageRecipient, "imessage_read_enabled": imessageReadEnabled,
            "info_channel": routeInfo, "warn_channel": routeWarn, "urgent_channel": routeUrgent,
            "quiet_enabled": quietEnabled, "quiet_start": quietStart, "quiet_end": quietEnd,
            "merge_window_min": Int(mergeWindowMin) ?? 5, "daily_cap": Int(notifyDailyCap) ?? 40
        ]
        let bk = barkKeyInput.trimmingCharacters(in: .whitespacesAndNewlines)
        if !bk.isEmpty { body["bark_key"] = bk }
        post("/api/notify/config", body: body) { _ in
            self.barkKeyInput = ""
            self.showToast("已保存通知通道与分流规则")
        }
    }

    func testNotifyChannel(_ channel: String) {
        testingNotifyChannel = channel
        post("/api/notify/test", body: ["channel": channel], allowOkFalse: true, onFailure: { msg in
            self.testingNotifyChannel = ""
            self.showToast(msg)
        }) { data in
            self.testingNotifyChannel = ""
            if let data = data, let res = try? JSONDecoder().decode(TestResponse.self, from: data) {
                let name = channel == "imessage" ? "iMessage" : "Bark"
                if res.ok {
                    self.showToast("\(name) 测试成功（\(res.latency_ms ?? 0)ms）")
                } else {
                    self.showToast("\(name) 测试失败：\(res.detail ?? res.error ?? "请检查配置")")
                }
            }
        }
    }

    private func startFastPoll() {
        fastPollTimer?.invalidate()
        awaitingReplyUntil = Date().addingTimeInterval(60)
        fastPollTimer = Timer.scheduledTimer(withTimeInterval: 1.5, repeats: true) { [weak self] _ in
            if let until = self?.awaitingReplyUntil, Date() > until {
                self?.stopFastPoll()
                return
            }
            self?.refresh()
        }
    }

    func stopFastPoll() {
        fastPollTimer?.invalidate()
        fastPollTimer = nil
        awaitingReplyUntil = nil
        pendingChatTarget = nil
        pendingChatText = nil
    }

    private func startStewardFastPoll() {
        stewardFastPollTimer?.invalidate()
        stewardAwaitingReplyUntil = Date().addingTimeInterval(60)
        stewardFastPollTimer = Timer.scheduledTimer(withTimeInterval: 1.5, repeats: true) { [weak self] _ in
            if let until = self?.stewardAwaitingReplyUntil, Date() > until {
                self?.stopStewardFastPoll()
                return
            }
            self?.refresh()
        }
    }

    func stopStewardFastPoll() {
        stewardFastPollTimer?.invalidate()
        stewardFastPollTimer = nil
        stewardAwaitingReplyUntil = nil
    }

    func saveStewardConfig() {
        let body: [String: Any] = [
            "enabled": stewardEnabled,
            "model_agent_id": stewardModelId,
            "system_prompt": stewardPrompt,
            "group_system_prompt": stewardGroupPrompt,
            "proxy_forward_enabled": stewardProxyForward,
            "auto_reply_enabled": stewardAutoReply,
            "sync_app_to_imessage": stewardSyncToIMessage,
            "auto_memory_enabled": stewardAutoMemory
        ]
        post("/api/steward/config", body: body) { _ in
            self.showToast("已保存 助手设置")
        }
    }

    func pickStewardMediaFiles() {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = true
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowedFileTypes = ["png", "jpg", "jpeg", "webp", "gif", "heic"]
        panel.prompt = "选择图片"
        if panel.runModal() == .OK {
            for url in panel.urls {
                let path = url.path
                if !stewardPendingMediaPaths.contains(path) {
                    stewardPendingMediaPaths.append(path)
                }
            }
        }
    }

    func removeStewardMediaPath(_ path: String) {
        stewardPendingMediaPaths.removeAll { $0 == path }
    }

    func sendStewardMessage() {
        guard !stewardIsSending else { return }
        let txt = stewardInputText.trimmingCharacters(in: .whitespacesAndNewlines)
        let media = stewardPendingMediaPaths
        guard !txt.isEmpty || !media.isEmpty else { return }
        let baseMaxId = snapshot?.steward?.chats.filter { $0.role == "assistant" }.map(\.id).max() ?? 0
        stewardIsSending = true
        let body: [String: Any] = [
            "text": txt,
            "media_paths": media,
            "sync_to_imessage": stewardSyncToIMessage
        ]
        post("/api/steward/send", body: body, onFailure: { msg in
            self.stewardIsSending = false
            self.showToast(msg)
        }) { _ in
            self.stewardIsSending = false
            self.stewardInputText = ""
            self.stewardPendingMediaPaths = []
            self.lastKnownStewardMaxId = baseMaxId
            self.startStewardFastPoll()
        }
    }

    func clearStewardChats(mode: String) {
        post("/api/steward/clear", body: ["mode": mode]) { _ in
            self.showToast(mode == "reset_context" ? "已重置管家对话上下文" : "已清空管家聊天记录")
        }
    }

    func saveStewardMemory() {
        let txt = stewardNewMemoryText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !txt.isEmpty else { return }
        let scope = stewardMemoryScope
        let body: [String: Any] = [
            "content": txt,
            "category": stewardNewMemoryCategory,
            "scope": scope
        ]
        post("/api/steward/memory/save", body: body) { _ in
            self.stewardNewMemoryText = ""
            self.showToast(scope == "group" ? "已保存到群聊助手记忆" : "已保存到工作助手记忆")
        }
    }

    func deleteStewardMemory(_ id: Int) {
        post("/api/steward/memory/delete", body: ["id": id]) { _ in
            self.showToast("已删除该条记忆")
        }
    }

    func clearAllStewardMemories() {
        let scope = stewardMemoryScope
        post("/api/steward/memory/delete", body: ["clear_all": true, "scope": scope]) { _ in
            self.showToast(scope == "group" ? "已清空群聊助手记忆" : "已清空工作助手记忆")
        }
    }

    private func sendDesktopNotification(title: String, body: String, userInfo: [AnyHashable: Any] = [:]) {
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        content.userInfo = userInfo
        let req = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(req, withCompletionHandler: nil)
    }

    private func processApprovalNotifications() {
        let pendingApprovals = Set(approvals.filter { $0.status == "pending" }.map(\.id))
        if !hasSeededApprovals {
            hasSeededApprovals = true
            notifiedApprovalIds = pendingApprovals
            return
        }
        for a in approvals where a.status == "pending" && !notifiedApprovalIds.contains(a.id) {
            notifiedApprovalIds.insert(a.id)
            let title = tasks.first(where: { $0.id == a.task_id })?.title ?? a.task_id
            sendDesktopNotification(title: "AIComms 待拍板审批", body: title, userInfo: ["tab": "tasks"])
        }
    }

    private func processFailedTaskNotifications() {
        let failedKeys = Set(tasks.filter { $0.status == "failed" }.map { "\($0.id)#\($0.attempt)" })
        if !hasSeededFailedTasks {
            hasSeededFailedTasks = true
            notifiedFailedTaskIds = failedKeys
            return
        }
        for t in tasks where t.status == "failed" {
            let key = "\(t.id)#\(t.attempt)"
            if !notifiedFailedTaskIds.contains(key) {
                notifiedFailedTaskIds.insert(key)
                sendDesktopNotification(title: "AIComms 任务执行失败", body: t.title, userInfo: ["tab": "tasks"])
            }
        }
    }

    private func processReplyNotifications(snap: StateSnapshot) {
        let replies = snap.notify.timeline
            .filter { $0.direction == "in" && $0.kind == "reply" }
            .sorted { $0.raw_id < $1.raw_id }
        let maxId = replies.last?.raw_id ?? 0
        if !hasSeededReplies {
            hasSeededReplies = true
            lastNotifiedReplyId = maxId
            return
        }
        let newReplies = replies.filter { $0.raw_id > lastNotifiedReplyId }
        if maxId > lastNotifiedReplyId {
            lastNotifiedReplyId = maxId
        }
        let isVisibleFront = NSApp.isActive && (AppDelegate.shared?.mainWindow?.isVisible ?? false)
        if !isVisibleFront {
            for item in newReplies {
                sendDesktopNotification(
                    title: "\(displayName(for: item.peer)) 回复了你",
                    body: String(item.body.prefix(120)),
                    userInfo: ["tab": "notify"]
                )
            }
        }
    }

    func sendMessageToAgent() {
        guard !isSendingChat else { return }
        let txt = composeText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !txt.isEmpty else { return }
        let tgt = composeTarget
        let baseMaxId = snapshot?.notify.timeline.filter {
            $0.direction == "in" && $0.kind == "reply" && $0.peer == tgt
        }.map(\.raw_id).max() ?? 0
        isSendingChat = true
        post("/api/notify/send", body: ["target": tgt, "text": txt], onFailure: { msg in
            self.isSendingChat = false
            self.showToast(msg)
        }) { _ in
            self.isSendingChat = false
            self.composeText = ""
            self.lastKnownReplyMaxId = baseMaxId
            self.pendingChatTarget = tgt
            self.pendingChatText = txt
            self.showToast("已发送给 \(self.displayName(for: tgt))")
            self.startFastPoll()
        }
    }

    func resetChatContext() {
        post("/api/notify/reset_chat", body: [:]) { _ in
            self.showToast("已清空对话上下文，接下来将开启新话题")
        }
    }

    func ackMessage(_ rawId: Int) {
        post("/api/notify/ack", body: ["id": rawId]) { _ in
            self.showToast("已标记为已处理")
        }
    }

    func deleteTimelineItem(_ item: TimelineItem) {
        post("/api/notify/delete", body: ["uid": item.uid, "direction": item.direction, "raw_id": item.raw_id]) { _ in
            self.showToast("已删除该条消息")
        }
    }

    func clearTimeline(filter: String) {
        post("/api/notify/clear", body: ["filter": filter]) { _ in
            let label: String
            switch filter {
            case "ai_chat": label = "已清除 AI 对话消息"
            case "in":      label = "已清除 AI 发给我的消息"
            case "out":     label = "已清除我发给 AI 的消息"
            case "pending": label = "已清除待拍板消息"
            default:        label = "已一键清空全部消息"
            }
            self.showToast(label)
        }
    }

    func displayName(for peerId: String) -> String {
        if let a = snapshot?.agents.first(where: { $0.id == peerId }) {
            return a.display_name
        }
        if peerId == "system" { return "系统" }
        if peerId.isEmpty { return "广播" }
        return peerId
    }

    func runEstimate() {
        guard !estAgentId.isEmpty else { return }
        post("/api/estimate", body: [
            "id": estAgentId, "chars": Int(estCharsText) ?? 12000, "rounds": Int(estRoundsText) ?? 3
        ]) { data in
            if let data = data, let res = try? JSONDecoder().decode(EstimateResponse.self, from: data) {
                self.estResult = res.estimate
            }
        }
    }

    // MARK: Tasks & Approvals Actions

    func refreshTasks() {
        if let url = URL(string: "\(baseEndpoint)/api/tasks/summary") {
            URLSession.shared.dataTask(with: url) { data, _, _ in
                guard let data = data,
                      let res = try? JSONDecoder().decode(TaskSummaryResponse.self, from: data),
                      let summary = res.summary else { return }
                DispatchQueue.main.async { self.taskSummary = summary }
            }.resume()
        }
        if let url = URL(string: "\(baseEndpoint)/api/tasks?limit=100") {
            URLSession.shared.dataTask(with: url) { data, _, _ in
                guard let data = data,
                      let res = try? JSONDecoder().decode(TasksResponse.self, from: data),
                      let items = res.tasks else { return }
                DispatchQueue.main.async {
                    self.tasks = items.sorted { $0.created_at > $1.created_at }
                    self.processFailedTaskNotifications()
                }
            }.resume()
        }
        if let url = URL(string: "\(baseEndpoint)/api/approvals?status=pending") {
            URLSession.shared.dataTask(with: url) { data, _, _ in
                guard let data = data,
                      let res = try? JSONDecoder().decode(ApprovalsResponse.self, from: data),
                      let items = res.approvals else { return }
                DispatchQueue.main.async {
                    self.approvals = items
                    self.processApprovalNotifications()
                }
            }.resume()
        }
        if let url = URL(string: "\(baseEndpoint)/api/schedules") {
            URLSession.shared.dataTask(with: url) { data, _, _ in
                guard let data = data,
                      let res = try? JSONDecoder().decode(SchedulesResponse.self, from: data) else { return }
                DispatchQueue.main.async {
                    self.schedulerAvailable = res.available ?? true
                    self.schedules = res.schedules ?? []
                }
            }.resume()
        }
    }

    func createTask() {
        let title = newTaskTitle.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !title.isEmpty else { return }
        let prompt = newTaskPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        var role = ""
        var assignee = ""
        if newTaskTarget.hasPrefix("role:") {
            role = String(newTaskTarget.dropFirst(5))
        } else if newTaskTarget.hasPrefix("agent:") {
            assignee = String(newTaskTarget.dropFirst(6))
        } else {
            assignee = newTaskTarget
        }
        let deps: [String] = Array(newTaskDependencyIds)
        let body: [String: Any] = [
            "title": title,
            "description": prompt,
            "role": role,
            "assignee": assignee,
            "require_approval": newTaskRequireApproval,
            "dependencies": deps,
            "payload": prompt.isEmpty ? [:] : ["prompt": prompt]
        ]
        post("/api/tasks/create", body: body) { _ in
            self.newTaskTitle = ""
            self.newTaskPrompt = ""
            self.newTaskRequireApproval = false
            self.newTaskDependencyIds = []
            self.showNewTaskForm = false
            self.showToast("已派发任务：\(title)")
        }
    }

    private func postCreateTask(_ body: [String: Any], completion: @escaping (String?) -> Void) {
        guard let url = URL(string: "\(baseEndpoint)/api/tasks/create"),
              let data = try? JSONSerialization.data(withJSONObject: body) else {
            completion(nil)
            return
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = data
        URLSession.shared.dataTask(with: req) { respData, _, _ in
            let tid: String?
            if let d = respData,
               let parsed = try? JSONDecoder().decode(TaskCreateResponse.self, from: d),
               parsed.ok {
                tid = parsed.task?.id
            } else {
                tid = nil
            }
            DispatchQueue.main.async { completion(tid) }
        }.resume()
    }

    func dispatchWorkflow() {
        let topic = workflowTopic.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !topic.isEmpty else { return }
        let tmpl = workflowTemplateId
        let finalApproval = workflowFinalApproval
        showWorkflowSheet = false
        workflowTopic = ""

        if tmpl == "three_hop" {
            let s1: [String: Any] = [
                "title": "[1/3 预处理] \(topic)",
                "role": "preprocess_primary",
                "payload": ["prompt": "请提炼以下主题的核心背景、关键约束与待解决问题，输出结构化要点：\n\n\(topic)"]
            ]
            postCreateTask(s1) { id1 in
                guard let id1 = id1 else { self.showToast("派发第 1 步失败"); return }
                let s2: [String: Any] = [
                    "title": "[2/3 方案生成] \(topic)",
                    "role": "build_primary",
                    "dependencies": [id1],
                    "payload": ["prompt": "请基于上游提炼的要点，给出完整可执行方案与具体步骤：\n\n主题：\(topic)"]
                ]
                self.postCreateTask(s2) { id2 in
                    guard let id2 = id2 else { self.showToast("派发第 2 步失败"); return }
                    let s3: [String: Any] = [
                        "title": "[3/3 复核定稿] \(topic)",
                        "role": "audit_primary",
                        "dependencies": [id2],
                        "require_approval": finalApproval,
                        "payload": ["prompt": "请复核上游方案的潜在风险、遗漏边界与可行性，并输出最终定稿建议。"]
                    ]
                    self.postCreateTask(s3) { _ in
                        self.refreshTasks()
                        self.showToast("已一键派发 3 步串联工作流")
                    }
                }
            }
        } else {
            let a: [String: Any] = [
                "title": "[并行A·研发视角] \(topic)",
                "role": "build_primary",
                "payload": ["prompt": "请从工程实现、技术可行性与落地成本角度分析以下主题：\n\n\(topic)"]
            ]
            let b: [String: Any] = [
                "title": "[并行B·方案视角] \(topic)",
                "role": "design_primary",
                "payload": ["prompt": "请从整体架构、用户体验与风险控制角度分析以下主题：\n\n\(topic)"]
            ]
            let group = DispatchGroup()
            var idA: String?
            var idB: String?
            group.enter()
            postCreateTask(a) { id in idA = id; group.leave() }
            group.enter()
            postCreateTask(b) { id in idB = id; group.leave() }
            group.notify(queue: .main) {
                let deps = [idA, idB].compactMap { $0 }
                guard deps.count == 2 else { self.showToast("并行任务创建失败"); return }
                let c: [String: Any] = [
                    "title": "[汇总结论] \(topic)",
                    "role": "audit_primary",
                    "dependencies": deps,
                    "require_approval": finalApproval,
                    "payload": ["prompt": "请综合以上两路并行分析，对比共识与分歧，给出最终推荐结论与行动清单。"]
                ]
                self.postCreateTask(c) { _ in
                    self.refreshTasks()
                    self.showToast("已派发双模型并行 + 汇总工作流")
                }
            }
        }
    }

    func cleanupTasks(days: Int) {
        post("/api/tasks/cleanup", body: ["days": days]) { data in
            if let d = data,
               let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
               let cnt = obj["deleted"] as? Int {
                self.showToast("已清理 \(cnt) 条历史任务")
            } else {
                self.showToast("已清理历史任务")
            }
        }
    }

    func taskAction(id: String, action: String, completion: (() -> Void)? = nil) {
        post("/api/tasks/\(id)/\(action)", body: [:]) { _ in
            let label: String
            switch action {
            case "pause":  label = "已暂停任务"
            case "resume": label = "已恢复任务"
            case "cancel": label = "已取消任务"
            case "retry":  label = "已重跑任务"
            default:       label = "已更新任务"
            }
            self.showToast(label)
            completion?()
        }
    }

    func decideApproval(id: String, approve: Bool) {
        let note = (approvalNotes[id] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let action = approve ? "approve" : "reject"
        post("/api/approvals/\(id)/\(action)", body: ["note": note]) { _ in
            self.approvalNotes.removeValue(forKey: id)
            self.showToast(approve ? "已批准任务执行" : "已驳回任务")
        }
    }

    func computedSchedulePayload() -> (triggerType: String, cronExpr: String, intervalSeconds: Int, preview: String) {
        let comps = Calendar.current.dateComponents([.hour, .minute], from: newSchedTime)
        let h = comps.hour ?? 8
        let m = comps.minute ?? 30
        let hhmm = String(format: "%02d:%02d", h, m)
        switch newSchedFreqMode {
        case "daily":
            return ("cron", "\(m) \(h) * * *", 0, "每天 \(hhmm)")
        case "workdays":
            return ("cron", "\(m) \(h) * * 1-5", 0, "每个工作日 \(hhmm)")
        case "weekly":
            let order = [1, 2, 3, 4, 5, 6, 0]
            let labels = [1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 0: "日"]
            let picked = order.filter { newSchedWeekdays.contains($0) }
            let days = picked.isEmpty ? [1] : picked
            let cronDays = days.map(String.init).joined(separator: ",")
            let dayNames = days.compactMap { labels[$0] }.joined(separator: "、")
            return ("cron", "\(m) \(h) * * \(cronDays)", 0, "每周\(dayNames) \(hhmm)")
        default:
            let mins = max(1, newSchedIntervalMinutes)
            let text = mins >= 60 && mins % 60 == 0 ? "每 \(mins / 60) 小时" : "每 \(mins) 分钟"
            return ("interval", "", mins * 60, text)
        }
    }

    func openNewSchedule() {
        editingScheduleId = nil
        newSchedName = ""
        newSchedPrompt = ""
        newSchedFreqMode = "workdays"
        newSchedTime = Calendar.current.date(bySettingHour: 8, minute: 30, second: 0, of: Date()) ?? Date()
        newSchedWeekdays = [1]
        newSchedIntervalMinutes = 60
        newSchedTarget = "role:preprocess_primary"
        newSchedWorkflowTemplate = ""
        newSchedRequireApproval = false
        showNewScheduleSheet = true
    }

    func openEditSchedule(_ sched: ScheduleItem) {
        editingScheduleId = sched.id
        newSchedWeekdays = [1]
        newSchedName = sched.name
        newSchedPrompt = sched.prompt
        newSchedWorkflowTemplate = sched.workflow_template ?? ""
        newSchedRequireApproval = sched.require_approval
        if !sched.assignee.isEmpty {
            newSchedTarget = "agent:\(sched.assignee)"
        } else if !sched.role.isEmpty {
            newSchedTarget = "role:\(sched.role)"
        } else {
            newSchedTarget = "role:preprocess_primary"
        }
        if sched.trigger_type == "interval" {
            newSchedFreqMode = "interval"
            newSchedIntervalMinutes = max(1, sched.interval_seconds / 60)
        } else {
            let parts = sched.cron_expr.split(separator: " ").map(String.init)
            if parts.count == 5 {
                let m = Int(parts[0]) ?? 30
                let h = Int(parts[1]) ?? 8
                newSchedTime = Calendar.current.date(bySettingHour: h, minute: m, second: 0, of: Date()) ?? Date()
                let dow = parts[4]
                if dow == "*" {
                    newSchedFreqMode = "daily"
                } else if dow == "1-5" {
                    newSchedFreqMode = "workdays"
                } else {
                    newSchedFreqMode = "weekly"
                    let nums = Set(dow.split(separator: ",").compactMap { Int($0) })
                    newSchedWeekdays = nums.isEmpty ? [1] : nums
                }
            } else {
                newSchedFreqMode = "daily"
            }
        }
        showNewScheduleSheet = true
    }

    func createSchedule() {
        let name = newSchedName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty else { return }
        let prompt = newSchedPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        var role = ""
        var assignee = ""
        if newSchedWorkflowTemplate.isEmpty {
            if newSchedTarget.hasPrefix("role:") {
                role = String(newSchedTarget.dropFirst(5))
            } else if newSchedTarget.hasPrefix("agent:") {
                assignee = String(newSchedTarget.dropFirst(6))
            } else {
                assignee = newSchedTarget
            }
        }
        let spec = computedSchedulePayload()
        let body: [String: Any] = [
            "name": name,
            "trigger_type": spec.triggerType,
            "cron_expr": spec.cronExpr,
            "interval_seconds": spec.intervalSeconds,
            "task_title": name,
            "prompt": prompt,
            "role": role,
            "assignee": assignee,
            "workflow_template": newSchedWorkflowTemplate,
            "require_approval": newSchedRequireApproval,
        ]
        let isEdit = (editingScheduleId != nil)
        let endpoint = isEdit ? "/api/schedules/\(editingScheduleId!)/update" : "/api/schedules/create"
        post(endpoint, body: body) { _ in
            self.editingScheduleId = nil
            self.newSchedName = ""
            self.newSchedPrompt = ""
            self.newSchedWorkflowTemplate = ""
            self.newSchedRequireApproval = false
            self.showNewScheduleSheet = false
            self.showToast(isEdit ? "已更新定时计划（\(spec.preview)）" : "已创建定时计划（\(spec.preview)）")
        }
    }

    func toggleSchedule(id: String, enabled: Bool) {
        post("/api/schedules/\(id)/toggle", body: ["enabled": enabled]) { _ in
            self.showToast(enabled ? "已启用定时计划" : "已暂停定时计划")
        }
    }

    func runScheduleNow(id: String) {
        post("/api/schedules/\(id)/run", body: [:]) { _ in
            self.showToast("已立即触发定时任务")
        }
    }

    func deleteSchedule(id: String) {
        post("/api/schedules/\(id)/delete", body: [:]) { _ in
            self.showToast("已删除定时计划")
        }
    }

    func openTaskById(_ taskId: String) {
        if let existing = tasks.first(where: { $0.id == taskId }) {
            openTaskDetail(existing)
            return
        }
        guard let url = URL(string: "\(baseEndpoint)/api/tasks/\(taskId)") else { return }
        URLSession.shared.dataTask(with: url) { data, _, _ in
            if let d = data,
               let resp = try? JSONDecoder().decode(TaskCreateResponse.self, from: d),
               let fetched = resp.task {
                DispatchQueue.main.async { self.openTaskDetail(fetched) }
            } else {
                DispatchQueue.main.async { self.showToast("未找到任务 \(taskId)") }
            }
        }.resume()
    }

    func openTaskDetail(_ task: TaskItem) {
        selectedTask = task
        selectedTaskArtifacts = []
        selectedTaskEvents = []
        loadingTaskDetail = true

        let group = DispatchGroup()
        var fetchedArtifacts: [TaskArtifactItem] = []
        var fetchedEvents: [TaskEventItem] = []

        if let artURL = URL(string: "\(baseEndpoint)/api/tasks/\(task.id)/artifacts") {
            group.enter()
            URLSession.shared.dataTask(with: artURL) { data, _, _ in
                defer { group.leave() }
                if let data = data,
                   let resp = try? JSONDecoder().decode(TaskArtifactsResponse.self, from: data),
                   let items = resp.artifacts {
                    fetchedArtifacts = items
                }
            }.resume()
        }

        if let evtURL = URL(string: "\(baseEndpoint)/api/tasks/\(task.id)/events?limit=100") {
            group.enter()
            URLSession.shared.dataTask(with: evtURL) { data, _, _ in
                defer { group.leave() }
                if let data = data,
                   let resp = try? JSONDecoder().decode(TaskEventsResponse.self, from: data),
                   let items = resp.events {
                    fetchedEvents = items
                }
            }.resume()
        }

        group.notify(queue: .main) {
            if self.selectedTask?.id == task.id {
                self.selectedTaskArtifacts = fetchedArtifacts
                self.selectedTaskEvents = fetchedEvents
                self.loadingTaskDetail = false
            }
        }
    }
}

struct MarkdownText: View {
    let text: String
    let fontSize: CGFloat
    let color: Color
    private let parsedAttributed: AttributedString?

    init(text: String, fontSize: CGFloat = 13, color: Color = Theme.textPrimary) {
        self.text = text
        self.fontSize = fontSize
        self.color = color
        self.parsedAttributed = try? AttributedString(
            markdown: text,
            options: AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        )
    }

    var body: some View {
        if let attr = parsedAttributed {
            Text(attr)
                .font(.system(size: fontSize))
                .foregroundStyle(color)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        } else {
            Text(text)
                .font(.system(size: fontSize))
                .foregroundStyle(color)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

// MARK: - Reusable Native macOS 26+ Components

struct AppearanceTogglePill: View {
    @ObservedObject var store: CommsStore

    var body: some View {
        HStack(spacing: 2) {
            ForEach(AppearanceMode.allCases) { mode in
                let active = (store.appearance == mode)
                Button {
                    store.setAppearance(mode)
                } label: {
                    Image(systemName: mode.icon)
                        .font(.system(.subheadline, weight: .medium))
                        .foregroundStyle(active ? Theme.accent : Theme.textSecondary)
                        .frame(minWidth: 28, minHeight: 28)
                        .background(active ? Theme.cardBg : Color.clear)
                        .clipShape(Capsule())
                        .contentShape(Capsule())
                        .help(mode.label + "模式")
                }
                .buttonStyle(.plain)
                .accessibilityLabel("切换为" + mode.label + "模式")
                .accessibilityAddTraits(active ? .isSelected : [])
            }
        }
        .padding(2)
        .background(Theme.cardElevated)
        .clipShape(Capsule())
    }
}

struct ModeRadioCard: View {
    let currentMode: String
    let onSelect: (String) -> Void

    private let items: [(id: String, title: String, subtitle: String)] = [
        ("active", "正常模式", "桌面端与纯 API 接力按预算规则正常运行"),
        ("pause_api", "仅停纯 API", "暂停全部 API 计费调用，桌面端接力照常运行"),
        ("pause_all", "全部暂停", "暂停所有自动接力，仅保留本地记录与手动操作")
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Image(systemName: "arrow.triangle.branch")
                    .font(.system(.body, weight: .semibold))
                    .foregroundStyle(Theme.accent)
                Text("运行模式")
                    .font(.system(.body, weight: .semibold))
                    .foregroundStyle(Theme.accent)
                Spacer()
            }
            .padding(.horizontal, 18)
            .padding(.top, 16)
            .padding(.bottom, 10)

            ForEach(Array(items.enumerated()), id: \.element.id) { idx, item in
                let active = (currentMode == item.id)
                Button {
                    onSelect(item.id)
                } label: {
                    HStack(spacing: 12) {
                        Image(systemName: "checkmark")
                            .font(.system(.callout, weight: .bold))
                            .foregroundStyle(active ? Theme.accent : .clear)
                            .frame(width: 16)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.title)
                                .font(.headline)
                                .foregroundStyle(active ? Theme.accent : Theme.textPrimary)
                            if active {
                                Text(item.subtitle)
                                    .font(.subheadline)
                                    .foregroundStyle(Theme.textSecondary)
                            }
                        }
                        Spacer()
                    }
                    .padding(.horizontal, 18)
                    .padding(.vertical, active ? 13 : 11)
                    .background(active ? Theme.cardElevated.opacity(0.85) : Color.clear)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)

                if idx < items.count - 1 {
                    Divider().opacity(0.45).padding(.leading, 46)
                }
            }
        }
        .background(Theme.cardBg)
        .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .strokeBorder(Theme.hairline, lineWidth: 0.75)
        )
    }
}

struct CompactBudgetRow: View {
    let label: String
    let value: Double
    let range: ClosedRange<Double>
    let step: Double
    let presets: [Double]
    let prefix: String
    let suffix: String
    @Binding var textValue: String
    let onSelect: (Double) -> Void
    let onTextChange: (String) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(label)
                    .font(.system(.body, weight: .medium))
                    .foregroundStyle(Theme.textPrimary)
                Spacer()
                HStack(spacing: 6) {
                    ForEach(presets, id: \.self) { p in
                        let isSelected = abs((Double(textValue) ?? -1) - p) < 0.01
                        Button {
                            onSelect(p)
                        } label: {
                            Text("\(prefix)\(Int(p))\(suffix)")
                                .font(.subheadline.monospacedDigit())
                                .padding(.horizontal, 9)
                                .padding(.vertical, 4)
                                .background(isSelected ? Theme.accent : Theme.cardElevated)
                                .foregroundStyle(isSelected ? .white : Theme.textPrimary)
                                .clipShape(Capsule())
                        }
                        .buttonStyle(.plain)
                    }
                    HStack(spacing: 2) {
                        if !prefix.isEmpty { Text(prefix).font(.caption).foregroundStyle(Theme.textSecondary) }
                        TextField("0", text: Binding(get: { textValue }, set: { onTextChange($0) }))
                            .textFieldStyle(.plain)
                            .font(.system(.callout, design: .rounded, weight: .semibold).monospacedDigit())
                            .foregroundStyle(Theme.textPrimary)
                            .multilineTextAlignment(.trailing)
                            .frame(width: 48)
                        if !suffix.isEmpty { Text(suffix).font(.caption).foregroundStyle(Theme.textSecondary) }
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(Theme.cardElevated)
                    .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                }
            }
            Slider(
                value: Binding(
                    get: { min(max(value, range.lowerBound), range.upperBound) },
                    set: { onSelect($0) }
                ),
                in: range,
                step: step
            )
            .tint(Theme.accent)
        }
    }
}

// MARK: - Menu Bar Popover (AI & User Messages Only)

struct MenuBarPopoverView: View {
    @ObservedObject var store = CommsStore.shared

    var timeline: [TimelineItem] {
        store.snapshot?.notify.timeline ?? []
    }
    var recentMessages: [TimelineItem] {
        Array(timeline.prefix(8))
    }
    var pendingCount: Int {
        store.snapshot?.notify.pending_count ?? 0
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .center) {
                Text("AI 与我发的消息")
                    .font(.system(.title3, weight: .bold))
                    .foregroundStyle(Theme.textPrimary)
                Spacer()
                if pendingCount > 0 {
                    Text("\(pendingCount) 条待拍板")
                        .font(.system(.subheadline, weight: .semibold).monospacedDigit())
                        .foregroundStyle(Theme.warning)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(Theme.warning.opacity(0.16))
                        .clipShape(Capsule())
                } else {
                    Text("共 \(timeline.count) 条")
                        .font(.system(.callout, weight: .medium).monospacedDigit())
                        .foregroundStyle(Theme.textSecondary)
                }
            }

            if let snap = store.snapshot {
                let dailySpent = snap.usage.global_daily_cost_cny
                let dailyLimit = max(0.01, snap.global_budget.daily_limit_cny)
                let ratio = min(1.0, max(0.0, dailySpent / dailyLimit))
                Button {
                    CommsStore.shared.selectedTab = .overview
                    AppDelegate.shared?.closePopoverAndOpenMain()
                } label: {
                    VStack(alignment: .leading, spacing: 5) {
                        HStack(spacing: 5) {
                            Image(systemName: "chart.bar.fill")
                                .font(.caption)
                                .foregroundStyle(Theme.accent)
                            Text("今日 AI 用量")
                                .font(.system(.subheadline, weight: .semibold))
                                .foregroundStyle(Theme.textSecondary)
                            Spacer()
                            Text(String(format: "¥%.3f / ¥%.0f", dailySpent, dailyLimit))
                                .font(.system(.subheadline, weight: .bold).monospacedDigit())
                                .foregroundStyle(Theme.textPrimary)
                        }
                        GeometryReader { geo in
                            ZStack(alignment: .leading) {
                                Capsule()
                                    .fill(Theme.cardElevated)
                                Capsule()
                                    .fill(ratio >= 0.8 ? Theme.danger : Theme.accent)
                                    .frame(width: max(3, geo.size.width * ratio))
                            }
                        }
                        .frame(height: 5)
                        HStack {
                            Text(String(format: "%d 次调用", snap.usage.global_daily_calls))
                            Spacer()
                            Text(String(format: "本月 ¥%.2f", snap.usage.global_monthly_cost_cny))
                        }
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(Theme.textSecondary)
                    }
                    .padding(10)
                    .background(Theme.cardBg)
                    .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .stroke(Theme.accent.opacity(0.16), lineWidth: 0.75)
                    )
                }
                .buttonStyle(.plain)
            }

            Divider().opacity(0.45)

            if recentMessages.isEmpty {
                VStack(spacing: 6) {
                    Image(systemName: "bubble.left.and.bubble.right")
                        .font(.title2)
                        .foregroundStyle(Theme.textSecondary)
                    Text("暂无 AI 或我发送的消息")
                        .font(.callout)
                        .foregroundStyle(Theme.textSecondary)
                }
                .frame(maxWidth: .infinity, alignment: .center)
                .padding(.vertical, 22)
            } else {
                ScrollView {
                    VStack(spacing: 10) {
                        ForEach(Array(recentMessages.enumerated()), id: \.element.id) { idx, item in
                            let peerLabel = store.displayName(for: item.peer)
                            VStack(alignment: .leading, spacing: 5) {
                                HStack(spacing: 6) {
                                    Text(item.direction == "out" ? "我 → \(peerLabel)" : "\(peerLabel) → 我")
                                        .font(.system(.callout, weight: .semibold))
                                        .foregroundStyle(item.direction == "out" ? Theme.accent : Theme.textPrimary)
                                        .lineLimit(1)
                                    Spacer()
                                    Text(String(item.created_at.suffix(8)))
                                        .font(.caption.monospacedDigit())
                                        .foregroundStyle(Theme.textSecondary)
                                    Text(item.status_label)
                                        .font(.system(.caption, weight: .medium))
                                        .foregroundStyle(item.pending ? Theme.warning : (item.direction == "out" ? Theme.positive : Theme.textSecondary))
                                        .padding(.horizontal, 6)
                                        .padding(.vertical, 1.5)
                                        .background((item.pending ? Theme.warning : (item.direction == "out" ? Theme.positive : Theme.textSecondary)).opacity(0.14))
                                        .clipShape(Capsule())
                                }

                                if !item.title.isEmpty {
                                    Text(item.title)
                                        .font(.system(.callout, weight: .medium))
                                        .foregroundStyle(Theme.textPrimary)
                                        .lineLimit(1)
                                }

                                Text(item.body)
                                    .font(.callout)
                                    .foregroundStyle(Theme.textSecondary)
                                    .lineLimit(2)
                                    .fixedSize(horizontal: false, vertical: true)

                                if item.pending && item.direction == "in" {
                                    HStack {
                                        Spacer()
                                        Button {
                                            store.ackMessage(item.raw_id)
                                        } label: {
                                            Text("标为已处理")
                                                .font(.system(.caption, weight: .medium))
                                                .foregroundStyle(Theme.accent)
                                                .padding(.horizontal, 8)
                                                .padding(.vertical, 2.5)
                                                .background(Theme.accent.opacity(0.12))
                                                .clipShape(Capsule())
                                        }
                                        .buttonStyle(.plain)
                                    }
                                }
                            }
                            .padding(.vertical, 2)

                            if idx < recentMessages.count - 1 {
                                Divider().opacity(0.35)
                            }
                        }
                    }
                }
                .frame(maxHeight: 320)
            }

            Divider().opacity(0.45)

            HStack(spacing: 8) {
                Text("上次更新 \(store.lastUpdatedLabel)")
                    .font(.subheadline)
                    .foregroundStyle(Theme.textSecondary)
                Spacer()
                Button {
                    AppDelegate.shared?.quitApp()
                } label: {
                    Text("退出")
                        .font(.system(.callout, weight: .medium))
                        .foregroundStyle(Theme.danger)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(Theme.danger.opacity(0.10))
                        .clipShape(Capsule())
                }
                .buttonStyle(.plain)
                Button {
                    AppDelegate.shared?.closePopoverAndOpenNotify()
                } label: {
                    Text("查看全部消息")
                        .font(.system(.callout, weight: .medium))
                        .foregroundStyle(Theme.textPrimary)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 6)
                        .nativeGlassCapsule()
                }
                .buttonStyle(.plain)
            }
        }
        .padding(18)
        .frame(width: 340)
        .background(Theme.canvasBg)
        .preferredColorScheme(store.appearance.colorScheme)
    }
}

// MARK: - Native AppKit 120fps Draggable Alert Threshold Slider

final class SmoothAlertSliderNSView: NSView {
    var spent: Double = 0
    var limit: Double = 50
    var serverWarnPct: Int = 80
    var onCommit: ((Int, @escaping () -> Void) -> Void)?

    private var isDragging: Bool = false
    private var isHovering: Bool = false
    private var dragRatio: Double? = nil
    private var pendingCommitPct: Int? = nil
    private var trackingAreaRef: NSTrackingArea?

    override var isFlipped: Bool { true }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    func syncFromSwiftUI(spent: Double, limit: Double, warnPct: Int, onCommit: @escaping (Int, @escaping () -> Void) -> Void) {
        self.spent = spent
        self.limit = max(1.0, limit)
        self.onCommit = onCommit
        if let pending = pendingCommitPct, pending == warnPct {
            pendingCommitPct = nil
        }
        self.serverWarnPct = warnPct
        if !isDragging {
            needsDisplay = true
        }
    }

    func clearPendingCommit() {
        pendingCommitPct = nil
        dragRatio = nil
        needsDisplay = true
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let old = trackingAreaRef { removeTrackingArea(old) }
        let area = NSTrackingArea(
            rect: bounds,
            options: [.mouseEnteredAndExited, .mouseMoved, .activeInKeyWindow, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(area)
        trackingAreaRef = area
    }

    override func mouseEntered(with event: NSEvent) {
        isHovering = true
        NSCursor.pointingHand.set()
        needsDisplay = true
    }

    override func mouseExited(with event: NSEvent) {
        isHovering = false
        if !isDragging { NSCursor.arrow.set() }
        needsDisplay = true
    }

    private func ratioForPoint(_ pt: NSPoint) -> Double {
        let pad: CGFloat = 9.0
        let usable = max(1.0, bounds.width - pad * 2)
        let raw = Double((pt.x - pad) / usable)
        return min(0.99, max(0.10, raw))
    }

    override func mouseDown(with event: NSEvent) {
        isDragging = true
        let pt = convert(event.locationInWindow, from: nil)
        dragRatio = ratioForPoint(pt)
        NSCursor.closedHand.set()
        needsDisplay = true

        // Native AppKit tracking loop: zero ScrollView interference, zero SwiftUI diffing during drag
        while isDragging {
            guard let nextEvent = window?.nextEvent(matching: [.leftMouseDragged, .leftMouseUp]) else {
                break
            }
            let p = convert(nextEvent.locationInWindow, from: nil)
            dragRatio = ratioForPoint(p)
            needsDisplay = true
            if nextEvent.type == .leftMouseUp {
                isDragging = false
                break
            }
        }

        let finalRatio = dragRatio ?? (Double(serverWarnPct) / 100.0)
        let finalPct = min(99, max(10, Int((finalRatio * 100.0).rounded())))
        dragRatio = nil
        pendingCommitPct = finalPct
        if isHovering { NSCursor.pointingHand.set() } else { NSCursor.arrow.set() }
        needsDisplay = true

        if finalPct != serverWarnPct {
            onCommit?(finalPct) { [weak self] in
                self?.clearPendingCommit()
            }
        } else {
            pendingCommitPct = nil
        }
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        let isDark = effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua

        let pad: CGFloat = 9.0
        let usableW = max(20.0, bounds.width - pad * 2)
        let activeRatio: Double = dragRatio ?? (Double(pendingCommitPct ?? serverWarnPct) / 100.0)
        let activePct = min(99, max(10, Int((activeRatio * 100.0).rounded())))
        let clampedLimit = max(1.0, limit)
        let usageRatio = min(1.0, max(0.0, spent / clampedLimit))
        let warnAmount = clampedLimit * activeRatio
        let crossedCap = usageRatio >= 1.0
        let crossedWarn = usageRatio >= activeRatio

        let accentColor = isDark
            ? NSColor(calibratedRed: 0.196, green: 0.541, blue: 1.000, alpha: 1.0)
            : NSColor(calibratedRed: 0.039, green: 0.451, blue: 0.969, alpha: 1.0)
        let warningColor = isDark
            ? NSColor(calibratedRed: 0.980, green: 0.667, blue: 0.149, alpha: 1.0)
            : NSColor(calibratedRed: 0.882, green: 0.510, blue: 0.059, alpha: 1.0)
        let dangerColor = isDark
            ? NSColor(calibratedRed: 1.000, green: 0.388, blue: 0.388, alpha: 1.0)
            : NSColor(calibratedRed: 0.878, green: 0.204, blue: 0.204, alpha: 1.0)
        let trackColor = isDark
            ? NSColor(calibratedRed: 0.220, green: 0.220, blue: 0.235, alpha: 1.0)
            : NSColor(calibratedRed: 0.920, green: 0.930, blue: 0.945, alpha: 1.0)
        let knobFillColor = isDark
            ? NSColor(calibratedRed: 0.145, green: 0.145, blue: 0.153, alpha: 1.0)
            : NSColor.white
        let fillColor = crossedCap ? dangerColor : (crossedWarn ? warningColor : accentColor)

        let knobCenterX = pad + usableW * CGFloat(activeRatio)

        // 1. Floating Alert Badge Pill
        let badgeText = String(format: "警报线 ¥%.1f (%d%%)", warnAmount, activePct)
        let attrs: [NSAttributedString.Key: Any] = [
            .font: NSFont.monospacedDigitSystemFont(ofSize: 11.5, weight: .semibold),
            .foregroundColor: warningColor
        ]
        let textSize = (badgeText as NSString).size(withAttributes: attrs)
        let badgeW = textSize.width + 18
        let badgeH: CGFloat = 20
        let badgeX = min(max(0, knobCenterX - badgeW / 2), bounds.width - badgeW)
        let badgeRect = NSRect(x: badgeX, y: 1, width: badgeW, height: badgeH)
        let badgePath = NSBezierPath(roundedRect: badgeRect, xRadius: badgeH / 2, yRadius: badgeH / 2)
        warningColor.withAlphaComponent(isDragging ? 0.24 : 0.16).setFill()
        badgePath.fill()
        (badgeText as NSString).draw(
            at: NSPoint(x: badgeRect.minX + 9, y: badgeRect.minY + (badgeH - textSize.height) / 2 - 0.5),
            withAttributes: attrs
        )

        // 2. Background Track Capsule
        let trackY: CGFloat = 31
        let trackH: CGFloat = 9
        let trackRect = NSRect(x: 0, y: trackY, width: bounds.width, height: trackH)
        let trackPath = NSBezierPath(roundedRect: trackRect, xRadius: trackH / 2, yRadius: trackH / 2)
        trackColor.setFill()
        trackPath.fill()

        // 3. Usage Fill Capsule
        if usageRatio > 0 {
            let fillW = max(trackH, bounds.width * CGFloat(usageRatio))
            let fillRect = NSRect(x: 0, y: trackY, width: min(bounds.width, fillW), height: trackH)
            let fillPath = NSBezierPath(roundedRect: fillRect, xRadius: trackH / 2, yRadius: trackH / 2)
            fillColor.setFill()
            fillPath.fill()
        }

        // 4. Draggable Amber Knob
        let knobD: CGFloat = isDragging ? 19 : (isHovering ? 18 : 17)
        let knobRect = NSRect(
            x: knobCenterX - knobD / 2,
            y: trackY + trackH / 2 - knobD / 2,
            width: knobD,
            height: knobD
        )
        NSGraphicsContext.saveGraphicsState()
        let shadow = NSShadow()
        shadow.shadowColor = NSColor.black.withAlphaComponent(isDragging ? 0.40 : 0.26)
        shadow.shadowBlurRadius = isDragging ? 5 : 3
        shadow.shadowOffset = NSSize(width: 0, height: -1)
        shadow.set()
        let knobPath = NSBezierPath(ovalIn: knobRect)
        knobFillColor.setFill()
        knobPath.fill()
        NSGraphicsContext.restoreGraphicsState()

        warningColor.setStroke()
        knobPath.lineWidth = isDragging ? 3.0 : 2.5
        knobPath.stroke()
    }
}

struct SmoothAlertSliderView: NSViewRepresentable {
    let spent: Double
    let limit: Double
    let warnPct: Int
    let onCommit: (Int, @escaping () -> Void) -> Void

    func makeNSView(context: Context) -> SmoothAlertSliderNSView {
        let view = SmoothAlertSliderNSView()
        view.syncFromSwiftUI(spent: spent, limit: limit, warnPct: warnPct, onCommit: onCommit)
        return view
    }

    func updateNSView(_ nsView: SmoothAlertSliderNSView, context: Context) {
        nsView.syncFromSwiftUI(spent: spent, limit: limit, warnPct: warnPct, onCommit: onCommit)
    }
}

// MARK: - Main Window (Native NavigationSplitView + Calm Centered Reading Column)

struct MainDashboardView: View {
    @ObservedObject var store = CommsStore.shared
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var tasksBadge: Int {
        store.taskSummary?.pending_approvals ?? store.approvals.count
    }

    private var notifyBadge: Int {
        store.snapshot?.notify.pending_count ?? 0
    }

    private var stewardBadge: Int {
        store.snapshot?.steward?.forwards.filter { $0.status == "open" }.count ?? 0
    }

    var body: some View {
        NavigationSplitView {
            List(selection: $store.selectedTab) {
                Section {
                    Label(SidebarTab.overview.rawValue, systemImage: SidebarTab.overview.icon)
                        .tag(SidebarTab.overview)
                }

                Section("连接") {
                    Label(SidebarTab.apis.rawValue, systemImage: SidebarTab.apis.icon)
                        .tag(SidebarTab.apis)
                    Label(SidebarTab.relay.rawValue, systemImage: SidebarTab.relay.icon)
                        .tag(SidebarTab.relay)
                    Label(SidebarTab.tasks.rawValue, systemImage: SidebarTab.tasks.icon)
                        .badge(tasksBadge)
                        .tag(SidebarTab.tasks)
                }

                Section("通知与账本") {
                    Label(SidebarTab.notify.rawValue, systemImage: SidebarTab.notify.icon)
                        .badge(notifyBadge)
                        .tag(SidebarTab.notify)
                    Label(SidebarTab.steward.rawValue, systemImage: SidebarTab.steward.icon)
                        .badge(stewardBadge)
                        .tag(SidebarTab.steward)
                    Label(SidebarTab.estimator.rawValue, systemImage: SidebarTab.estimator.icon)
                        .tag(SidebarTab.estimator)
                }
            }
            .listStyle(.sidebar)
            .navigationSplitViewColumnWidth(min: 200, ideal: 224, max: 260)
            .safeAreaInset(edge: .top, spacing: 0) {
                HStack(spacing: 8) {
                    Text("( · · )")
                        .font(.system(.headline, design: .rounded, weight: .bold))
                        .foregroundStyle(Theme.textPrimary)
                        .accessibilityHidden(true)
                    Text("AIComms")
                        .font(.headline)
                        .foregroundStyle(Theme.textPrimary)
                    Spacer()
                }
                .padding(.horizontal, 16)
                .padding(.top, 10)
                .padding(.bottom, 8)
            }
            .safeAreaInset(edge: .bottom, spacing: 0) {
                VStack(spacing: 8) {
                    if let snap = store.snapshot {
                        let dailySpent = snap.usage.global_daily_cost_cny
                        let dailyLimit = max(0.01, snap.global_budget.daily_limit_cny)
                        let ratio = min(1.0, max(0.0, dailySpent / dailyLimit))
                        Button {
                            store.selectedTab = .overview
                        } label: {
                            VStack(alignment: .leading, spacing: 5) {
                                HStack(spacing: 4) {
                                    Image(systemName: "chart.bar.fill")
                                        .font(.caption)
                                        .foregroundStyle(Theme.accent)
                                        .accessibilityHidden(true)
                                    Text("今日用量")
                                        .font(.subheadline.weight(.semibold))
                                        .foregroundStyle(Theme.textSecondary)
                                    Spacer()
                                    Text(String(format: "¥%.3f", dailySpent))
                                        .font(.subheadline.weight(.bold).monospacedDigit())
                                        .foregroundStyle(Theme.textPrimary)
                                }
                                GeometryReader { geo in
                                    ZStack(alignment: .leading) {
                                        Capsule()
                                            .fill(Theme.cardElevated)
                                        Capsule()
                                            .fill(ratio >= 0.8 ? Theme.danger : Theme.accent)
                                            .frame(width: max(3, geo.size.width * ratio))
                                    }
                                }
                                .frame(height: 5)
                                HStack {
                                    Text(String(format: "上限 ¥%.0f", dailyLimit))
                                    Spacer()
                                    Text(String(format: "本月 ¥%.2f", snap.usage.global_monthly_cost_cny))
                                }
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(Theme.textSecondary)
                            }
                            .padding(10)
                            .background(Theme.cardBg.opacity(0.92))
                            .clipShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 11, style: .continuous)
                                    .stroke(Theme.accent.opacity(0.16), lineWidth: 1)
                            )
                        }
                        .buttonStyle(.plain)
                        .accessibilityElement(children: .combine)
                        .accessibilityLabel(String(format: "今日用量 %.3f 元，上限 %.0f 元，本月 %.2f 元", dailySpent, dailyLimit, snap.usage.global_monthly_cost_cny))
                        .accessibilityHint("点击打开首页总览")
                    }

                    Divider().opacity(0.45)

                    HStack {
                        let online = store.snapshot?.notify_hub.online ?? false
                        Circle()
                            .fill(online ? Theme.positive : Theme.textSecondary.opacity(0.45))
                            .frame(width: 7, height: 7)
                            .accessibilityHidden(true)
                        Text(online ? "v2.4 · 在线" : "v2.4 · 离线")
                            .font(.subheadline)
                            .foregroundStyle(Theme.textSecondary)
                        Spacer()
                        AppearanceTogglePill(store: store)
                    }
                    .padding(.horizontal, 4)
                }
                .padding(.horizontal, 10)
                .padding(.top, 6)
                .padding(.bottom, 10)
            }
        } detail: {
            ZStack(alignment: .bottom) {
                Theme.canvasBg.ignoresSafeArea()

                Group {
                    switch store.selectedTab {
                    case .overview:  OverviewTabView(store: store)
                    case .apis:      ApisTabView(store: store)
                    case .relay:     RelayTabView(store: store)
                    case .tasks:     TasksTabView(store: store)
                    case .notify:    NotifyTabView(store: store)
                    case .steward:   StewardTabView(store: store)
                    case .estimator: EstimatorTabView(store: store)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)

                if !store.toast.isEmpty {
                    Text(store.toast)
                        .font(.callout.weight(.medium))
                        .foregroundStyle(Theme.textPrimary)
                        .padding(.horizontal, 18)
                        .padding(.vertical, 9)
                        .nativeGlassCapsule(interactive: false)
                        .padding(.bottom, 22)
                        .transition(reduceMotion ? .opacity : .move(edge: .bottom).combined(with: .opacity))
                        .accessibilityAddTraits(.isStaticText)
                }
            }
            .animation(reduceMotion ? nil : .easeInOut(duration: 0.2), value: store.toast)
        }
        .frame(minWidth: 960, minHeight: 660)
        .preferredColorScheme(store.appearance.colorScheme)
        .onChange(of: store.selectedTab) { tab in
            if tab == .tasks {
                store.refreshTasks()
            }
        }
        .sheet(isPresented: $store.showEditor) {
            AgentEditorSheet(store: store)
        }
        .sheet(item: $store.selectedTask) { task in
            TaskDetailSheet(store: store, task: task)
        }
        .sheet(isPresented: $store.showNewScheduleSheet) {
            NewScheduleSheet(store: store)
        }
        .sheet(isPresented: $store.showWorkflowSheet) {
            WorkflowTemplateSheet(store: store)
        }
    }
}

// MARK: - Tab 1: Overview (Calm Centered Column matching Screenshot 1)

struct OverviewTabView: View {
    @ObservedObject var store: CommsStore

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                if let snap = store.snapshot {
                    // Hero Row (Clean Title + Single Right Action Pill)
                    HStack(alignment: .center) {
                        VStack(alignment: .leading, spacing: 5) {
                            HStack(spacing: 10) {
                                ZStack {
                                    RoundedRectangle(cornerRadius: 9, style: .continuous)
                                        .fill(Theme.accent.opacity(0.16))
                                        .frame(width: 30, height: 30)
                                    Text("··")
                                        .font(.system(.headline, design: .rounded, weight: .black))
                                        .foregroundStyle(Theme.accent)
                                }
                                Text("AIComms")
                                    .font(.system(.title2, weight: .bold))
                                    .foregroundStyle(Theme.textPrimary)
                            }
                            let activeApiCount = snap.agents.filter { $0.transport == "openai_api" && $0.enabled }.count
                            Text(String(format: "今日 ¥%.2f / ¥%.0f  ·  本月 ¥%.2f / ¥%.0f  ·  %d 个活跃 API",
                                        snap.usage.global_daily_cost_cny, snap.global_budget.daily_limit_cny,
                                        snap.usage.global_monthly_cost_cny, snap.global_budget.monthly_limit_cny,
                                        activeApiCount))
                                .font(.callout.monospacedDigit())
                                .foregroundStyle(Theme.textSecondary)
                        }
                        Spacer()
                        NativeGlassGroup(spacing: 8) {
                            HStack(spacing: 8) {
                                Button {
                                    store.refresh()
                                    store.showToast("已刷新")
                                } label: {
                                    Image(systemName: "arrow.clockwise")
                                        .font(.system(.body, weight: .medium))
                                        .foregroundStyle(Theme.textPrimary)
                                        .frame(width: 34, height: 34)
                                        .nativeGlassCapsule()
                                }
                                .buttonStyle(.plain)
                                .help("刷新总览数据")
                                .accessibilityLabel("刷新总览数据")

                                Button {
                                    store.setRelayMode(snap.relay.mode == "active" ? "pause_all" : "active")
                                } label: {
                                    Text(snap.relay.mode == "active" ? "暂停" : "恢复")
                                        .font(.system(.body, weight: .semibold))
                                        .foregroundStyle(Theme.textPrimary)
                                        .padding(.horizontal, 20)
                                        .padding(.vertical, 8)
                                        .nativeGlassCapsule()
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }

                    // Mode Radio Card (Exact aesthetic of Screenshot 1 "出站模式")
                    ModeRadioCard(currentMode: snap.relay.mode) { newMode in
                        store.setRelayMode(newMode)
                    }


                    // Two Plush Summary Metric Cards
                    HStack(spacing: 14) {
                        PlushSpendCard(
                            icon: "sun.max",
                            title: "今日 API 花费",
                            spent: snap.usage.global_daily_cost_cny,
                            limit: snap.global_budget.daily_limit_cny,
                            detail: "\(snap.usage.global_daily_calls) 次调用 · \(snap.usage.global_daily_tokens) tok"
                        )
                        PlushSpendCard(
                            icon: "calendar",
                            title: "本月 API 花费",
                            spent: snap.usage.global_monthly_cost_cny,
                            limit: snap.global_budget.monthly_limit_cny,
                            detail: String(format: "本月 %d 次调用 · 历史累计 ¥%.2f", snap.usage.global_monthly_calls, snap.usage.global_total_cost_cny)
                        )
                    }

                    // 7-Day Trend Chart Card
                    SevenDayPlushCard(days: snap.usage.last_7_days)
                    ModelMetricsChartCard(store: store, agents: snap.agents)

                    // Plush Budget Controls Card
                    VStack(alignment: .leading, spacing: 16) {
                        HStack {
                            Text("额度与熔断")
                                .font(.system(.headline, weight: .semibold))
                                .foregroundStyle(Theme.textPrimary)
                            Spacer()
                            Toggle("触顶自动熔断", isOn: $store.hardStop)
                                .toggleStyle(.switch)
                                .controlSize(.small)
                                .font(.callout)
                                .foregroundStyle(Theme.textSecondary)
                        }

                        CompactBudgetRow(
                            label: "单日限额", value: store.dailyLimitVal, range: 0...200, step: 1,
                            presets: [5, 20, 50, 100], prefix: "¥", suffix: "",
                            textValue: $store.dailyLimitText,
                            onSelect: { store.setGlobalDaily($0) },
                            onTextChange: { store.syncGlobalDailyFromText($0) }
                        )
                        Divider().opacity(0.4)
                        CompactBudgetRow(
                            label: "月度上限", value: store.monthlyLimitVal, range: 0...2000, step: 10,
                            presets: [100, 300, 500, 1000], prefix: "¥", suffix: "",
                            textValue: $store.monthlyLimitText,
                            onSelect: { store.setGlobalMonthly($0) },
                            onTextChange: { store.syncGlobalMonthlyFromText($0) }
                        )
                        Divider().opacity(0.4)
                        CompactBudgetRow(
                            label: "单任务预算帽", value: store.stageLimitVal, range: 0...50, step: 1,
                            presets: [2, 5, 10, 20], prefix: "¥", suffix: "",
                            textValue: $store.stageLimitText,
                            onSelect: { store.setGlobalStage($0) },
                            onTextChange: { store.syncGlobalStageFromText($0) }
                        )
                        Divider().opacity(0.4)
                        CompactBudgetRow(
                            label: "预警通知阈值", value: store.warnPct, range: 50...95, step: 5,
                            presets: [70, 80, 90, 95], prefix: "", suffix: "%",
                            textValue: $store.warnPctText,
                            onSelect: { store.setWarnPct($0) },
                            onTextChange: { store.syncWarnPctFromText($0) }
                        )

                        HStack {
                            Spacer()
                            Button {
                                store.saveGlobalBudget()
                            } label: {
                                Text("保存额度")
                                    .font(.system(.body, weight: .semibold))
                                    .foregroundStyle(.white)
                                    .padding(.horizontal, 20)
                                    .padding(.vertical, 8)
                                    .background(Theme.accent)
                                    .clipShape(Capsule())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .plushCard()
                } else {
                    ProgressView("正在连接本地服务...")
                        .frame(maxWidth: .infinity, minHeight: 260)
                }
            }
            .frame(maxWidth: 740, alignment: .leading)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 28)
            .padding(.vertical, 26)
        }
    }
}

struct PlushSpendCard: View {
    let icon: String
    let title: String
    let spent: Double
    let limit: Double
    let detail: String

    var ratio: Double { limit > 0 ? min(1.0, spent / limit) : 0 }
    var barColor: Color { ratio >= 0.9 ? Theme.danger : (ratio >= 0.8 ? Theme.warning : Theme.accent) }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                Image(systemName: icon).font(.callout).foregroundStyle(Theme.textSecondary)
                Text(title).font(.system(.body, weight: .medium)).foregroundStyle(Theme.textSecondary)
                Spacer()
                Text("\(Int(ratio * 100))%").font(.system(.subheadline, weight: .semibold).monospacedDigit()).foregroundStyle(barColor)
            }
            HStack(alignment: .firstTextBaseline, spacing: 5) {
                Text(String(format: "¥%.2f", spent))
                    .font(.system(.largeTitle, design: .rounded, weight: .bold).monospacedDigit())
                    .foregroundStyle(Theme.textPrimary)
                Text(String(format: "/ ¥%.0f", limit))
                    .font(.system(.body, design: .rounded).monospacedDigit())
                    .foregroundStyle(Theme.textSecondary)
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Theme.cardElevated)
                    Capsule().fill(barColor).frame(width: max(5, geo.size.width * ratio))
                }
            }
            .frame(height: 5)
            Text(detail).font(.subheadline).foregroundStyle(Theme.textSecondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .plushCard()
    }
}

struct ModelMetricsChartCard: View {
    @ObservedObject var store: CommsStore
    let agents: [AgentItem]

    var activeApiAgents: [AgentItem] {
        agents.filter { $0.transport == "openai_api" && $0.usage.total_calls > 0 }
    }

    var maxVal: Double {
        let vals = activeApiAgents.map {
            store.chartMetric == "cost" ? $0.usage.monthly_cost_cny : Double($0.usage.avg_latency_ms)
        }
        return max(0.01, vals.max() ?? 0.01)
    }

    var body: some View {
        if !activeApiAgents.isEmpty {
            VStack(alignment: .leading, spacing: 14) {
                HStack {
                    Text("模型花费与耗时对比")
                        .font(.system(.headline, weight: .semibold))
                        .foregroundStyle(Theme.textPrimary)
                    Spacer()
                    Picker("", selection: $store.chartMetric) {
                        Text("本月花费 (¥)").tag("cost")
                        Text("平均延迟 (ms)").tag("latency")
                    }
                    .labelsHidden()
                    .pickerStyle(.segmented)
                    .frame(width: 210)
                }
                VStack(spacing: 10) {
                    ForEach(activeApiAgents) { agent in
                        let val = store.chartMetric == "cost" ? agent.usage.monthly_cost_cny : Double(agent.usage.avg_latency_ms)
                        let ratio = val > 0 ? max(0.04, min(1.0, val / maxVal)) : 0.02
                        let valText = store.chartMetric == "cost"
                            ? (val > 0 && val < 0.01 ? String(format: "¥%.3f", val) : String(format: "¥%.2f", val))
                            : "\(Int(val)) ms"
                        HStack(spacing: 10) {
                            Text(agent.display_name)
                                .font(.system(.callout, weight: .medium))
                                .foregroundStyle(Theme.textPrimary)
                                .frame(width: 120, alignment: .leading)
                                .lineLimit(1)
                                .help(agent.display_name)
                            GeometryReader { geo in
                                ZStack(alignment: .leading) {
                                    Capsule().fill(Theme.cardElevated)
                                    Capsule()
                                        .fill(store.chartMetric == "cost" ? Theme.accent : Theme.positive)
                                        .frame(width: max(6, geo.size.width * ratio))
                                }
                            }
                            .frame(height: 10)
                            Text(valText)
                                .font(.system(.subheadline, design: .rounded, weight: .semibold).monospacedDigit())
                                .foregroundStyle(Theme.textSecondary)
                                .lineLimit(1)
                                .minimumScaleFactor(0.8)
                                .frame(width: 78, alignment: .trailing)
                        }
                        .frame(height: 18)
                    }
                }
            }
            .plushCard()
        }
    }
}

struct SevenDayPlushCard: View {
    let days: [DaySpend]
    var maxSpend: Double { max(0.01, days.map { $0.cost_cny }.max() ?? 0.01) }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("近 7 日花费")
                    .font(.system(.headline, weight: .semibold))
                    .foregroundStyle(Theme.textPrimary)
                Spacer()
                let total7 = days.reduce(0.0) { $0 + $1.cost_cny }
                Text(String(format: "合计 ¥%.2f", total7))
                    .font(.system(.callout, weight: .medium).monospacedDigit())
                    .foregroundStyle(Theme.textSecondary)
            }
            HStack(alignment: .bottom, spacing: 14) {
                ForEach(days) { d in
                    let hRatio = d.cost_cny > 0 ? max(0.08, d.cost_cny / maxSpend) : 0.04
                    let isToday = (d.label == "今天")
                    VStack(spacing: 6) {
                        Text(d.cost_cny > 0 ? String(format: "¥%.2f", d.cost_cny) : "")
                            .font(.system(.caption, design: .rounded).monospacedDigit())
                            .foregroundStyle(Theme.textSecondary)
                            .frame(height: 13)
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .fill(d.cost_cny > 0 ? Theme.accent.opacity(isToday ? 1.0 : 0.72) : Theme.cardElevated)
                            .frame(width: 30, height: CGFloat(hRatio) * 74.0)
                        Text(isToday ? "今天" : String(d.day.suffix(5)))
                            .font(.subheadline.monospacedDigit())
                            .foregroundStyle(isToday ? Theme.textPrimary : Theme.textSecondary)
                    }
                    .frame(maxWidth: .infinity)
                }
            }
            .frame(height: 112, alignment: .bottom)
        }
        .plushCard()
    }
}

// MARK: - Tab 2: APIs & Keys

struct ApiCardDropDelegate: DropDelegate {
    let targetId: String
    let currentIds: [String]
    let store: CommsStore
    let enabled: Bool

    func validateDrop(info: DropInfo) -> Bool {
        enabled && store.draggingApiId != nil
    }

    func dropEntered(info: DropInfo) {
        guard enabled,
              let draggingId = store.draggingApiId,
              draggingId != targetId else { return }
        var order = currentIds
        guard let fromIdx = order.firstIndex(of: draggingId),
              let toIdx = order.firstIndex(of: targetId) else { return }
        withAnimation(.spring(response: 0.28, dampingFraction: 0.80)) {
            let item = order.remove(at: fromIdx)
            order.insert(item, at: toIdx)
            store.apiCustomOrder = order
        }
        UserDefaults.standard.set(order, forKey: "aicomms_api_order")
    }

    func dropUpdated(info: DropInfo) -> DropProposal? {
        DropProposal(operation: enabled ? .move : .forbidden)
    }

    func performDrop(info: DropInfo) -> Bool {
        guard enabled else { return false }
        withAnimation(.spring(response: 0.28, dampingFraction: 0.80)) {
            store.draggingApiId = nil
        }
        return true
    }
}

struct ApisTabView: View {
    @ObservedObject var store: CommsStore

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                HStack {
                    VStack(alignment: .leading, spacing: 3) {
                        Text("API 与密钥")
                            .font(.system(.title2, weight: .bold))
                            .foregroundStyle(Theme.textPrimary)
                        Text("密钥独立存于 .secrets.json（600 权限）；各模型累计用量与警报线可直接在卡片内拖动调节。")
                            .font(.callout)
                            .foregroundStyle(Theme.textSecondary)
                    }
                    Spacer()
                    Button {
                        store.openEditor(for: nil)
                    } label: {
                        Label("新增 API", systemImage: "plus")
                            .font(.system(.body, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 16)
                            .padding(.vertical, 8)
                            .background(Theme.accent)
                            .clipShape(Capsule())
                    }
                    .buttonStyle(.plain)
                }

                if let snap = store.snapshot {
                    // Unified Default Model Limit Bar (merged from Overview)
                    HStack(spacing: 10) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("单模型默认上限")
                                .font(.system(.headline, weight: .semibold))
                                .foregroundStyle(Theme.textPrimary)
                            Text("所有未自定义上限的模型默认以此为最大值，下方轨道圆点可左右拖动设警报线")
                                .font(.subheadline)
                                .foregroundStyle(Theme.textSecondary)
                        }
                        Spacer()
                        HStack(spacing: 4) {
                            Text("¥").font(.system(.callout, weight: .medium)).foregroundStyle(Theme.textSecondary)
                            TextField("50", text: $store.defaultModelLimitText)
                                .textFieldStyle(.plain)
                                .font(.system(.body, design: .rounded, weight: .semibold).monospacedDigit())
                                .foregroundStyle(Theme.textPrimary)
                                .multilineTextAlignment(.trailing)
                                .frame(width: 48)
                                .onSubmit {
                                    if let v = Double(store.defaultModelLimitText), v >= 1 {
                                        store.saveDefaultModelLimit(v)
                                    }
                                }
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(Theme.cardElevated)
                        .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                        .overlay(RoundedRectangle(cornerRadius: 9, style: .continuous).strokeBorder(Theme.accent.opacity(0.45), lineWidth: 1))

                        HStack(spacing: 5) {
                            ForEach([20.0, 50.0, 100.0, 200.0], id: \.self) { p in
                                let active = abs(snap.global_budget.default_model_limit_cny - p) < 0.01
                                Button {
                                    store.saveDefaultModelLimit(p)
                                } label: {
                                    Text("¥\(Int(p))")
                                        .font(.subheadline.monospacedDigit())
                                        .padding(.horizontal, 9)
                                        .padding(.vertical, 5)
                                        .background(active ? Theme.accent : Theme.cardElevated)
                                        .foregroundStyle(active ? .white : Theme.textPrimary)
                                        .clipShape(Capsule())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                    .plushCard(cornerRadius: 18, padding: 16)

                    let rawApiAgents = snap.agents.filter { $0.transport == "openai_api" }
                    let manualOrdered: [AgentItem] = {
                        var orderMap: [String: Int] = [:]
                        for (idx, aid) in store.apiCustomOrder.enumerated() { orderMap[aid] = idx }
                        return rawApiAgents.enumerated().sorted { a, b in
                            let ia = orderMap[a.element.id] ?? (10_000 + a.offset)
                            let ib = orderMap[b.element.id] ?? (10_000 + b.offset)
                            return ia < ib
                        }.map(\.element)
                    }()
                    let sortedApiAgents: [AgentItem] = {
                        switch store.apiSortMode {
                        case "calls":
                            return rawApiAgents.sorted {
                                $0.usage.total_calls != $1.usage.total_calls
                                    ? $0.usage.total_calls > $1.usage.total_calls
                                    : $0.usage.total_cost_cny > $1.usage.total_cost_cny
                            }
                        case "cost":
                            return rawApiAgents.sorted {
                                $0.usage.total_cost_cny != $1.usage.total_cost_cny
                                    ? $0.usage.total_cost_cny > $1.usage.total_cost_cny
                                    : $0.usage.total_calls > $1.usage.total_calls
                            }
                        case "ratio":
                            return rawApiAgents.sorted {
                                let r0 = $0.usage.total_cost_cny / max(1.0, $0.effective_limit_cny)
                                let r1 = $1.usage.total_cost_cny / max(1.0, $1.effective_limit_cny)
                                return r0 != r1 ? r0 > r1 : $0.usage.total_cost_cny > $1.usage.total_cost_cny
                            }
                        default:
                            return manualOrdered
                        }
                    }()
                    let isManualMode = (store.apiSortMode == "default")

                    HStack(spacing: 8) {
                        HStack(spacing: 6) {
                            Text("共 \(rawApiAgents.count) 个 API 通道")
                                .font(.subheadline)
                                .foregroundStyle(Theme.textSecondary)
                            if isManualMode {
                                Text("· 拖拽卡片可调整顺序")
                                    .font(.caption)
                                    .foregroundStyle(Theme.accent)
                            }
                        }
                        Spacer()
                        HStack(spacing: 2) {
                            ForEach([
                                ("default", "手动"),
                                ("calls", "按次数"),
                                ("cost", "按花费"),
                                ("ratio", "按占比")
                            ], id: \.0) { opt in
                                let active = (store.apiSortMode == opt.0)
                                Button {
                                    withAnimation(.spring(response: 0.32, dampingFraction: 0.82)) {
                                        store.apiSortMode = opt.0
                                    }
                                    UserDefaults.standard.set(opt.0, forKey: "aicomms_api_sort")
                                } label: {
                                    Text(opt.1)
                                        .font(.system(.caption, weight: active ? .semibold : .medium))
                                        .padding(.horizontal, 10)
                                        .padding(.vertical, 4)
                                        .background(active ? Theme.accent : Color.clear)
                                        .foregroundStyle(active ? .white : Theme.textSecondary)
                                        .clipShape(Capsule())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(2)
                        .background(Theme.cardElevated)
                        .clipShape(Capsule())
                    }
                    .padding(.horizontal, 2)

                    let manualIds = manualOrdered.map(\.id)
                    ForEach(sortedApiAgents) { agent in
                        let limit = max(1.0, agent.effective_limit_cny)
                        let spent = agent.usage.total_cost_cny
                        let usageRatio = min(1.0, max(0.0, spent / limit))
                        let warnRatio = min(0.99, max(0.10, Double(agent.warn_pct) / 100.0))
                        let crossedCap = usageRatio >= 1.0
                        let crossedWarn = usageRatio >= warnRatio
                        let isDraggingThis = isManualMode && store.draggingApiId == agent.id

                        VStack(alignment: .leading, spacing: 12) {
                            HStack(spacing: 10) {
                                if isManualMode {
                                    Image(systemName: "line.3.horizontal")
                                        .font(.system(.callout, weight: .medium))
                                        .foregroundStyle(Theme.textSecondary.opacity(0.65))
                                        .frame(width: 16)
                                        .help("拖动调整顺序")
                                }
                                Circle()
                                    .fill(agent.enabled && agent.has_key ? Theme.positive : Theme.textSecondary.opacity(0.35))
                                    .frame(width: 8, height: 8)
                                Text(agent.display_name)
                                    .font(.system(.headline, weight: .semibold))
                                    .foregroundStyle(Theme.textPrimary)
                                Text(agent.model)
                                    .font(.system(.subheadline, design: .monospaced))
                                    .foregroundStyle(Theme.textSecondary)
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 2)
                                    .background(Theme.cardElevated)
                                    .clipShape(Capsule())
                                if crossedWarn {
                                    Label(crossedCap ? "已触顶" : "已触发警报", systemImage: "exclamationmark.circle.fill")
                                        .font(.system(.caption, weight: .semibold))
                                        .foregroundStyle(crossedCap ? Theme.danger : Theme.warning)
                                        .padding(.horizontal, 7)
                                        .padding(.vertical, 2.5)
                                        .background((crossedCap ? Theme.danger : Theme.warning).opacity(0.16))
                                        .clipShape(Capsule())
                                }
                                if !agent.fallback_agent_id.isEmpty {
                                    Text("兜底 → \(agent.fallback_agent_id)")
                                        .font(.subheadline)
                                        .foregroundStyle(Theme.warning)
                                }
                                Spacer()
                                Toggle("", isOn: Binding(
                                    get: { agent.enabled },
                                    set: { store.toggleAgentEnabled(agent, enabled: $0) }
                                ))
                                .toggleStyle(.switch)
                                .controlSize(.small)
                                .labelsHidden()
                            }

                            HStack(spacing: 14) {
                                Text(agent.has_key ? "密钥 \(agent.masked_key)" : "未填写密钥")
                                    .foregroundStyle(agent.has_key ? Theme.textSecondary : Theme.warning)
                                Text(String(format: "¥%.1f / ¥%.1f (每百万tok)", agent.price_in_per_1m_cny, agent.price_out_per_1m_cny))
                                    .foregroundStyle(Theme.textSecondary)
                                Spacer()
                                Text(String(format: "今日 ¥%.3f / ¥%.0f", agent.usage.daily_cost_cny, agent.daily_limit_cny))
                                    .font(.system(.callout, weight: .semibold).monospacedDigit())
                                    .foregroundStyle(Theme.textPrimary)
                            }
                            .font(.callout)

                            // Integrated Per-Model Usage Progress & 120fps Alert Slider
                            VStack(alignment: .leading, spacing: 6) {
                                HStack(spacing: 8) {
                                    Text(String(format: "累计已用 ¥%.2f / 上限 ¥%.0f  ·  %d 次调用", spent, limit, agent.usage.total_calls))
                                        .font(.system(.subheadline, design: .rounded, weight: .medium).monospacedDigit())
                                        .foregroundStyle(Theme.textSecondary)
                                    Spacer()
                                    if store.editingLimitAgentId == agent.id {
                                        HStack(spacing: 4) {
                                            TextField("0=默认", text: $store.customLimitInput)
                                                .textFieldStyle(.roundedBorder)
                                                .font(.subheadline.monospacedDigit())
                                                .frame(width: 64)
                                                .onSubmit {
                                                    let v = Double(store.customLimitInput) ?? 0
                                                    store.saveAgentCustomLimit(agent.id, limit: v)
                                                }
                                            Button("定") {
                                                let v = Double(store.customLimitInput) ?? 0
                                                store.saveAgentCustomLimit(agent.id, limit: v)
                                            }
                                            .buttonStyle(.borderedProminent)
                                            .controlSize(.mini)
                                            Button("默认") {
                                                store.saveAgentCustomLimit(agent.id, limit: 0)
                                            }
                                            .buttonStyle(.bordered)
                                            .controlSize(.mini)
                                        }
                                    } else {
                                        Button {
                                            store.customLimitInput = agent.usage_limit_cny > 0 ? store.formatNum(agent.usage_limit_cny) : ""
                                            store.editingLimitAgentId = agent.id
                                        } label: {
                                            Text(agent.usage_limit_cny > 0 ? "自定义 ¥\(Int(agent.usage_limit_cny))" : "自定义上限")
                                                .font(.system(.caption, weight: .medium))
                                                .foregroundStyle(Theme.textSecondary)
                                                .padding(.horizontal, 8)
                                                .padding(.vertical, 3)
                                                .background(Theme.cardElevated)
                                                .clipShape(Capsule())
                                        }
                                        .buttonStyle(.plain)
                                    }
                                }

                                SmoothAlertSliderView(
                                    spent: spent,
                                    limit: limit,
                                    warnPct: agent.warn_pct
                                ) { finalPct, rollback in
                                    store.saveAgentWarnPct(agent.id, pct: finalPct, onFailure: rollback)
                                }
                                .frame(height: 46)
                            }

                            Divider().opacity(0.45)

                            HStack {
                                Text(String(format: "月额度 ¥%.0f · 预警 %d%% · %@",
                                            agent.monthly_limit_cny, agent.warn_pct, agent.hard_stop ? "超额熔断" : "仅提醒"))
                                    .font(.subheadline)
                                    .foregroundStyle(Theme.textSecondary)
                                Spacer()
                                Button {
                                    store.testingId = agent.id
                                    store.post("/api/agent/test", body: ["id": agent.id]) { data in
                                        store.testingId = ""
                                        if let data = data, let res = try? JSONDecoder().decode(TestResponse.self, from: data) {
                                            store.showToast(res.ok ? "\(agent.display_name) 连通（\(res.latency_ms ?? 0)ms）" : "测试失败：\(res.error ?? "未知")")
                                        }
                                    }
                                } label: {
                                    Text(store.testingId == agent.id ? "测试中..." : "测连通")
                                        .font(.system(.callout, weight: .medium))
                                        .foregroundStyle(Theme.textPrimary)
                                        .padding(.horizontal, 12)
                                        .padding(.vertical, 5)
                                        .background(Theme.cardElevated)
                                        .clipShape(Capsule())
                                }
                                .buttonStyle(.plain)
                                .disabled(store.testingId == agent.id || (!agent.has_key && agent.provider != "ollama"))

                                Button {
                                    store.openEditor(for: agent)
                                } label: {
                                    Text("编辑")
                                        .font(.system(.callout, weight: .medium))
                                        .foregroundStyle(Theme.accent)
                                        .padding(.horizontal, 12)
                                        .padding(.vertical, 5)
                                        .background(Theme.accent.opacity(0.12))
                                        .clipShape(Capsule())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .plushCard()
                        .opacity(isDraggingThis ? 0.50 : 1.0)
                        .scaleEffect(isDraggingThis ? 0.985 : 1.0)
                        .animation(.spring(response: 0.28, dampingFraction: 0.80), value: store.draggingApiId)
                        .onDrag {
                            guard isManualMode else { return NSItemProvider() }
                            store.draggingApiId = agent.id
                            return NSItemProvider(object: agent.id as NSString)
                        }
                        .onDrop(
                            of: [UTType.plainText],
                            delegate: ApiCardDropDelegate(
                                targetId: agent.id,
                                currentIds: manualIds,
                                store: store,
                                enabled: isManualMode
                            )
                        )
                    }
                }
            }
            .frame(maxWidth: 740, alignment: .leading)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 28)
            .padding(.vertical, 26)
        }
    }
}

struct AgentEditorSheet: View {
    @ObservedObject var store: CommsStore

    var otherApiAgents: [AgentItem] {
        (store.snapshot?.agents ?? []).filter { $0.transport == "openai_api" && $0.id != store.edId }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Text(store.editingExisting == nil ? "新增纯 API 通道" : "编辑 \(store.editingExisting!.display_name)")
                    .font(.system(.title3, weight: .bold))
                    .foregroundStyle(Theme.textPrimary)
                Spacer()
                Text("3 步完成")
                    .font(.callout)
                    .foregroundStyle(Theme.textSecondary)
            }

            Divider().opacity(0.45)

            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("1. 选择服务商与模型").font(.system(.body, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                        HStack(spacing: 4) {
                            ForEach(store.currentPresets()) { preset in
                                let active = (store.edProvider == preset.id)
                                Button { store.applyProviderPreset(preset.id) } label: {
                                    Text(preset.name)
                                        .font(.callout)
                                        .padding(.horizontal, 10)
                                        .padding(.vertical, 6)
                                        .background(active ? Theme.accent : Color.clear)
                                        .foregroundStyle(active ? .white : Theme.textPrimary)
                                        .clipShape(Capsule())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .padding(3)
                        .background(Theme.cardElevated)
                        .clipShape(Capsule())

                        if let preset = store.selectedPreset(), !preset.models.isEmpty {
                            Picker("模型", selection: Binding(
                                get: { store.edModel },
                                set: { mid in
                                    if let m = preset.models.first(where: { $0.id == mid }) {
                                        store.applyPresetModel(m, providerName: preset.name)
                                    } else { store.edModel = mid }
                                }
                            )) {
                                ForEach(preset.models) { m in
                                    Text("\(m.label) · ¥\(Int(m.price_in))/¥\(Int(m.price_out))").tag(m.id)
                                }
                            }
                        }
                        if store.edProvider == "custom" || store.edProvider == "ark" {
                            TextField(store.edProvider == "ark" ? "接入点 Endpoint ID" : "模型名", text: $store.edModel).textFieldStyle(.roundedBorder)
                        }
                        if store.edProvider == "custom" {
                            TextField("接口地址 (.../v1)", text: $store.edBaseUrl).textFieldStyle(.roundedBorder)
                        }
                    }

                    Divider().opacity(0.45)

                    VStack(alignment: .leading, spacing: 10) {
                        Text("2. 密钥与连通性测试").font(.system(.body, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                        HStack(spacing: 8) {
                            Group {
                                if store.edShowKey {
                                    TextField(store.editingExisting?.has_key == true ? "留空保留现有密钥（\(store.editingExisting!.masked_key)）" : "粘贴 API Key", text: $store.edApiKey)
                                } else {
                                    SecureField(store.editingExisting?.has_key == true ? "留空保留现有密钥（\(store.editingExisting!.masked_key)）" : "粘贴 API Key", text: $store.edApiKey)
                                }
                            }
                            .textFieldStyle(.roundedBorder)
                            Button { store.edShowKey.toggle() } label: {
                                Image(systemName: store.edShowKey ? "eye.slash" : "eye")
                                    .foregroundStyle(Theme.textSecondary)
                                    .frame(minWidth: 28, minHeight: 28)
                            }
                            .buttonStyle(.borderless)
                            .accessibilityLabel(store.edShowKey ? "隐藏 API Key" : "显示 API Key")
                            Button { store.runInlineTest() } label: {
                                Text(store.edTestingInline ? "测试中" : "测连通")
                                    .font(.system(.callout, weight: .medium))
                                    .foregroundStyle(Theme.textPrimary)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 5)
                                    .background(Theme.cardElevated)
                                    .clipShape(Capsule())
                            }.buttonStyle(.plain).disabled(store.edTestingInline)
                        }
                        if !store.edInlineTestMsg.isEmpty {
                            Text(store.edInlineTestMsg)
                                .font(.system(.callout, weight: .medium))
                                .foregroundStyle(store.edInlineTestOk == false ? Theme.danger : Theme.positive)
                        }
                    }

                    Divider().opacity(0.45)

                    CompactBudgetRow(
                        label: "3. 单通道日限额", value: store.edDailyLimitVal, range: 0...100, step: 1,
                        presets: [5, 10, 20, 50], prefix: "¥", suffix: "",
                        textValue: $store.edDailyLimitText,
                        onSelect: { store.setEditorDaily($0) },
                        onTextChange: { store.syncEditorDailyFromText($0) }
                    )

                    Divider().opacity(0.45)

                    DisclosureGroup("高级设置（单价 / 月额度 / 兜底模型 / 协议说明）", isExpanded: $store.edShowAdvanced) {
                        VStack(alignment: .leading, spacing: 10) {
                            HStack(spacing: 10) {
                                TextField("唯一标识 id", text: $store.edId).textFieldStyle(.roundedBorder).disabled(store.editingExisting != nil)
                                TextField("显示名称", text: $store.edDisplayName).textFieldStyle(.roundedBorder)
                            }
                            TextField("接口地址 Base URL", text: $store.edBaseUrl).textFieldStyle(.roundedBorder)
                            HStack(spacing: 10) {
                                TextField("输入 ¥/1M", text: $store.edPriceIn).textFieldStyle(.roundedBorder)
                                TextField("输出 ¥/1M", text: $store.edPriceOut).textFieldStyle(.roundedBorder)
                                TextField("月额度 ¥", text: $store.edMonthlyLimit).textFieldStyle(.roundedBorder)
                                TextField("预警 %", text: $store.edWarnPct).textFieldStyle(.roundedBorder)
                            }
                            HStack(spacing: 12) {
                                TextField("max_tokens", text: $store.edMaxTokens).textFieldStyle(.roundedBorder).frame(width: 100)
                                Picker("兜底模型", selection: $store.edFallbackId) {
                                    Text("不自动降级").tag("")
                                    ForEach(otherApiAgents) { a in Text(a.display_name).tag(a.id) }
                                }
                            }
                            HStack(spacing: 18) {
                                Toggle("超额硬熔断", isOn: $store.edHardStop)
                                Toggle("保存后立即启用", isOn: $store.edEnabled)
                            }.font(.caption)
                            TextField("自定义提示词（留空仅注入纯交流协议原理，不设角色）", text: $store.edSystemPrompt).textFieldStyle(.roundedBorder)
                        }.padding(.top, 8)
                    }
                    .font(.system(.body, weight: .medium))
                    .foregroundStyle(Theme.textPrimary)
                }
            }

            Divider().opacity(0.45)

            HStack {
                if let ex = store.editingExisting {
                    Button("删除", role: .destructive) {
                        store.post("/api/agent/delete", body: ["id": ex.id]) { _ in
                            store.showToast("已删除 \(ex.display_name)"); store.showEditor = false
                        }
                    }
                }
                Spacer()
                Button { store.showEditor = false } label: {
                    Text("取消").font(.callout).foregroundStyle(Theme.textPrimary)
                        .padding(.horizontal, 14).padding(.vertical, 6).background(Theme.cardElevated).clipShape(Capsule())
                }.buttonStyle(.plain)
                Button { store.saveEditor() } label: {
                    Text("保存通道").font(.system(.callout, weight: .semibold)).foregroundStyle(.white)
                        .padding(.horizontal, 18).padding(.vertical, 6).background(Theme.accent).clipShape(Capsule())
                }.buttonStyle(.plain).disabled(store.edModel.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(22)
        .frame(width: 560, height: 550)
        .background(Theme.cardBg)
        .preferredColorScheme(store.appearance.colorScheme)
    }
}

// MARK: - Tab 3: Relay Status

struct RelayTabView: View {
    @ObservedObject var store: CommsStore

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                HStack {
                    VStack(alignment: .leading, spacing: 3) {
                        Text("接力状态")
                            .font(.system(.title2, weight: .bold))
                            .foregroundStyle(Theme.textPrimary)
                        if let r = store.snapshot?.relay {
                            Text("监听目录：\(r.active_dir)")
                                .font(.callout)
                                .foregroundStyle(Theme.textSecondary)
                        }
                    }
                    Spacer()
                }

                if let snap = store.snapshot {
                    let r = snap.relay
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Text("阶段：\(r.trigger.stage ?? "-")")
                                .font(.system(.headline, weight: .semibold))
                                .foregroundStyle(Theme.textPrimary)
                            Spacer()
                            Text("\(r.trigger.status ?? "IDLE") · 第 \(r.trigger.round ?? 0) 轮")
                                .font(.system(.callout, weight: .semibold))
                                .foregroundStyle(Theme.accent)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 3)
                                .background(Theme.accent.opacity(0.14))
                                .clipShape(Capsule())
                        }
                        HStack {
                            Text("目标节点：\(r.trigger.target ?? "-") · \(r.trigger.timestamp ?? "-")")
                                .font(.callout)
                                .foregroundStyle(Theme.textSecondary)
                            Spacer()
                            Text(String(format: "本阶段 API ¥%.3f / ¥%.0f", r.stage_spent_cny, snap.global_budget.default_stage_limit_cny))
                                .font(.system(.callout, weight: .medium).monospacedDigit())
                                .foregroundStyle(Theme.warning)
                        }
                        if let summary = r.trigger.summary, !summary.isEmpty {
                            Divider().opacity(0.45)
                            Text(summary).font(.body).foregroundStyle(Theme.textPrimary)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .plushCard()

                    if let h = snap.harness {
                        VStack(alignment: .leading, spacing: 12) {
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("OpenCode Harness 本地代理")
                                        .font(.system(.headline, weight: .semibold))
                                        .foregroundStyle(Theme.textPrimary)
                                    Text("代理地址：\(h.proxy_url)")
                                        .font(.system(size: 11.5).monospaced())
                                        .foregroundStyle(Theme.textSecondary)
                                }
                                Spacer()
                                Text(h.installed ? "CLI 已安装 (\(h.version))" : "CLI 未安装")
                                    .font(.system(.subheadline, weight: .semibold))
                                    .foregroundStyle(h.installed ? Theme.positive : Theme.warning)
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 3)
                                    .background((h.installed ? Theme.positive : Theme.warning).opacity(0.14))
                                    .clipShape(Capsule())
                            }

                            Divider().opacity(0.45)

                            HStack(spacing: 16) {
                                Toggle("启用 Harness", isOn: $store.harnessEnabled)
                                    .toggleStyle(.switch)
                                    .controlSize(.small)
                                    .font(.callout)
                                    .foregroundStyle(Theme.textPrimary)

                                Spacer()

                                HStack(spacing: 6) {
                                    Text("运行模式")
                                        .font(.callout)
                                        .foregroundStyle(Theme.textSecondary)
                                    Picker("", selection: $store.harnessMode) {
                                        Text("Plan（只读规划）").tag("plan")
                                        Text("Build（读写执行）").tag("build")
                                    }
                                    .pickerStyle(.segmented)
                                    .frame(width: 210)
                                }
                            }

                            HStack(spacing: 10) {
                                Text("工作目录")
                                    .font(.callout)
                                    .foregroundStyle(Theme.textSecondary)
                                    .frame(width: 56, alignment: .leading)
                                TextField("~ 或项目绝对路径", text: $store.harnessWorkspace)
                                    .textFieldStyle(.roundedBorder)
                                    .font(.system(size: 12.5).monospaced())
                            }

                            HStack(spacing: 10) {
                                Button("刷新 opencode.json") {
                                    store.syncOpenCodeConfig()
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.small)

                                Spacer()

                                Button("保存 Harness") {
                                    store.saveHarnessSettings()
                                }
                                .buttonStyle(.borderedProminent)
                                .controlSize(.small)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .plushCard()
                    }

                    VStack(alignment: .leading, spacing: 10) {
                        Text("最近接力产物")
                            .font(.system(.headline, weight: .semibold))
                            .foregroundStyle(Theme.textPrimary)
                        ForEach(r.recent_docs) { doc in
                            HStack {
                                Image(systemName: "doc.text").foregroundStyle(Theme.accent)
                                Text(doc.name).font(.body).foregroundStyle(Theme.textPrimary).lineLimit(1)
                                Spacer()
                                Text(String(format: "%.1f KB", doc.size_kb)).font(.caption.monospacedDigit()).foregroundStyle(Theme.textSecondary)
                                Button("打开") {
                                    NSWorkspace.shared.open(URL(fileURLWithPath: doc.path))
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.small)
                            }
                            .padding(.vertical, 2)
                        }
                    }
                    .plushCard()
                }
            }
            .frame(maxWidth: 740, alignment: .leading)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 28)
            .padding(.vertical, 26)
        }
    }
}

// MARK: - Tab 3.5: Tasks & Approvals Center

struct TasksTabView: View {
    @ObservedObject var store: CommsStore
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private let roleOptions: [(id: String, label: String)] = [
        ("role:preprocess_primary", "角色 · 预处理 (preprocess_primary)"),
        ("role:build_primary", "角色 · 代码构建 (build_primary)"),
        ("role:audit_primary", "角色 · 独立复核 (audit_primary)"),
        ("role:design_primary", "角色 · 架构设计 (design_primary)"),
        ("role:boss_reply_assistant", "角色 · 用户回复助手 (boss_reply_assistant)"),
        ("role:emergency_fallback", "角色 · 应急兜底 (emergency_fallback)")
    ]

    var filteredTasks: [TaskItem] {
        let statusFiltered: [TaskItem]
        switch store.taskFilter {
        case "active":
            statusFiltered = store.tasks.filter { ["pending", "queued", "running", "retry_wait", "paused"].contains($0.status) }
        case "waiting_approval":
            statusFiltered = store.tasks.filter { $0.status == "waiting_approval" }
        case "succeeded":
            statusFiltered = store.tasks.filter { $0.status == "succeeded" }
        case "failed":
            statusFiltered = store.tasks.filter { ["failed", "cancelled"].contains($0.status) }
        default:
            statusFiltered = store.tasks
        }
        let q = store.taskSearchText.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return statusFiltered }
        return statusFiltered.filter { t in
            t.title.lowercased().contains(q)
            || t.id.lowercased().contains(q)
            || t.description.lowercased().contains(q)
            || (t.result?.lowercased().contains(q) ?? false)
            || (t.error?.lowercased().contains(q) ?? false)
        }
    }

    func statusMeta(_ status: String) -> (label: String, color: Color) {
        switch status {
        case "pending":          return ("等待依赖", Theme.textSecondary)
        case "queued":           return ("排队中", Theme.accent)
        case "running":          return ("执行中", Theme.accent)
        case "waiting_approval": return ("待审批", Theme.warning)
        case "retry_wait":       return ("待重试", Theme.warning)
        case "paused":           return ("已暂停", Theme.textSecondary)
        case "succeeded":        return ("已完成", Theme.positive)
        case "failed":           return ("失败", Theme.danger)
        case "cancelled":        return ("已取消", Theme.textSecondary)
        default:                 return (status, Theme.textSecondary)
        }
    }

    func extractResultPreview(_ raw: String?) -> String {
        guard let raw = raw, !raw.isEmpty else { return "" }
        if let data = raw.data(using: .utf8),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            for key in ["reply", "result", "content", "text", "output"] {
                if let val = obj[key] as? String, !val.isEmpty {
                    return val.trimmingCharacters(in: .whitespacesAndNewlines)
                }
            }
        }
        return raw.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                HStack {
                    VStack(alignment: .leading, spacing: 3) {
                        Text("任务中心")
                            .font(.system(.title2, weight: .bold))
                            .foregroundStyle(Theme.textPrimary)
                        Text("SQLite 异步任务队列、角色自动路由、上游产物传递与人工审批门控")
                            .font(.callout)
                            .foregroundStyle(Theme.textSecondary)
                    }
                    Spacer()
                    Button {
                        store.refreshTasks()
                        store.showToast("已刷新任务列表")
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .font(.system(.body, weight: .medium))
                            .foregroundStyle(Theme.textPrimary)
                            .frame(width: 32, height: 32)
                            .nativeGlassCapsule()
                    }
                    .buttonStyle(.plain)
                    .help("刷新任务列表")
                    .accessibilityLabel("刷新任务列表")

                    Button {
                        store.showWorkflowSheet = true
                    } label: {
                        Label("工作流模板", systemImage: "point.3.connected.trianglepath.dotted")
                            .font(.system(.callout, weight: .semibold))
                            .foregroundStyle(Theme.accent)
                            .padding(.horizontal, 13)
                            .padding(.vertical, 8)
                            .background(Theme.accent.opacity(0.12))
                            .clipShape(Capsule())
                    }
                    .buttonStyle(.plain)

                    Button {
                        withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.18)) {
                            store.showNewTaskForm.toggle()
                        }
                    } label: {
                        Label(store.showNewTaskForm ? "收起表单" : "新建任务", systemImage: store.showNewTaskForm ? "chevron.up" : "plus")
                            .font(.system(.body, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 16)
                            .padding(.vertical, 8)
                            .background(Theme.accent)
                            .clipShape(Capsule())
                    }
                    .buttonStyle(.plain)
                }

                let sum = store.taskSummary
                let byStatus = sum?.by_status ?? [:]
                let runningCount = (byStatus["running"] ?? 0) + (byStatus["queued"] ?? 0) + (byStatus["pending"] ?? 0)
                let waitingCount = sum?.pending_approvals ?? store.approvals.count
                let doneCount = byStatus["succeeded"] ?? 0
                let failCount = byStatus["failed"] ?? 0
                HStack(spacing: 12) {
                    TaskStatPill(title: "总任务", value: "\(sum?.total ?? store.tasks.count)", color: Theme.textPrimary)
                    TaskStatPill(title: "进行中 / 排队", value: "\(runningCount)", color: Theme.accent)
                    TaskStatPill(title: "待审批", value: "\(waitingCount)", color: waitingCount > 0 ? Theme.warning : Theme.textSecondary)
                    TaskStatPill(title: "成功 / 失败", value: "\(doneCount) / \(failCount)", color: failCount > 0 ? Theme.danger : Theme.positive)
                }

                if store.showNewTaskForm {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("派发新任务")
                            .font(.system(.headline, weight: .semibold))
                            .foregroundStyle(Theme.textPrimary)
                        TextField("任务标题（例如：汇总今日策略日报）", text: $store.newTaskTitle)
                            .textFieldStyle(.roundedBorder)
                        HStack(spacing: 12) {
                            Picker("路由目标", selection: $store.newTaskTarget) {
                                Section("自动角色路由") {
                                    ForEach(roleOptions, id: \.id) { opt in
                                        Text(opt.label).tag(opt.id)
                                    }
                                }
                                if let agents = store.snapshot?.agents, !agents.isEmpty {
                                    Section("指定执行节点") {
                                        ForEach(agents) { a in
                                            Text("节点 · \(a.display_name) (\(a.id))").tag("agent:\(a.id)")
                                        }
                                    }
                                }
                            }
                            Toggle("执行前需人工审批", isOn: $store.newTaskRequireApproval)
                                .toggleStyle(.switch)
                                .controlSize(.small)
                                .font(.callout)
                        }
                        VStack(alignment: .leading, spacing: 6) {
                            HStack {
                                Text("前置依赖（可多选，留空为独立任务）")
                                    .font(.system(.callout, weight: .medium))
                                    .foregroundStyle(Theme.textSecondary)
                                if !store.newTaskDependencyIds.isEmpty {
                                    Text("已选 \(store.newTaskDependencyIds.count) 项")
                                        .font(.system(.subheadline, weight: .semibold))
                                        .padding(.horizontal, 7)
                                        .padding(.vertical, 2)
                                        .background(Theme.accent.opacity(0.14))
                                        .foregroundStyle(Theme.accent)
                                        .clipShape(Capsule())
                                    Button("清空") {
                                        store.newTaskDependencyIds.removeAll()
                                    }
                                    .buttonStyle(.plain)
                                    .font(.subheadline)
                                    .foregroundStyle(Theme.textSecondary)
                                }
                                Spacer()
                            }
                            if store.tasks.isEmpty {
                                Text("暂无可选前置任务")
                                    .font(.subheadline)
                                    .foregroundStyle(Theme.textSecondary)
                            } else {
                                ScrollView {
                                    VStack(alignment: .leading, spacing: 4) {
                                        ForEach(Array(store.tasks.prefix(15))) { t in
                                            let picked = store.newTaskDependencyIds.contains(t.id)
                                            Button {
                                                if picked {
                                                    store.newTaskDependencyIds.remove(t.id)
                                                } else {
                                                    store.newTaskDependencyIds.insert(t.id)
                                                }
                                            } label: {
                                                HStack(spacing: 8) {
                                                    Image(systemName: picked ? "checkmark.circle.fill" : "circle")
                                                        .font(.body)
                                                        .foregroundStyle(picked ? Theme.accent : Theme.textSecondary)
                                                    Text(t.title)
                                                        .font(.callout)
                                                        .foregroundStyle(Theme.textPrimary)
                                                        .lineLimit(1)
                                                    Spacer()
                                                    Text(t.status)
                                                        .font(.system(.caption, design: .monospaced))
                                                        .foregroundStyle(Theme.textSecondary)
                                                }
                                                .padding(.horizontal, 8)
                                                .padding(.vertical, 4)
                                                .background(picked ? Theme.accent.opacity(0.08) : Color.clear)
                                                .clipShape(RoundedRectangle(cornerRadius: 6))
                                            }
                                            .buttonStyle(.plain)
                                        }
                                    }
                                }
                                .frame(maxHeight: 115)
                                .padding(6)
                                .background(Theme.textSecondary.opacity(0.05))
                                .clipShape(RoundedRectangle(cornerRadius: 8))
                            }
                        }
                        TextField("任务指令 Prompt（留空则按标题执行）", text: $store.newTaskPrompt, axis: .vertical)
                            .textFieldStyle(.roundedBorder)
                            .lineLimit(2...5)
                        HStack {
                            Spacer()
                            Button("取消") {
                                store.showNewTaskForm = false
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.small)
                            Button("立即派发") {
                                store.createTask()
                            }
                            .buttonStyle(.borderedProminent)
                            .controlSize(.small)
                            .disabled(store.newTaskTitle.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        }
                    }
                    .plushCard()
                }

                if !store.approvals.isEmpty {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Label("待审批门控（\(store.approvals.count)）", systemImage: "hand.raised.fill")
                                .font(.system(.headline, weight: .semibold))
                                .foregroundStyle(Theme.warning)
                            Spacer()
                        }
                        ForEach(store.approvals) { appr in
                            let linked = store.tasks.first(where: { $0.id == appr.task_id })
                            VStack(alignment: .leading, spacing: 8) {
                                HStack {
                                    Text(linked?.title ?? appr.task_id)
                                        .font(.system(.headline, weight: .semibold))
                                        .foregroundStyle(Theme.textPrimary)
                                    Spacer()
                                    Text(String(appr.created_at.prefix(19)).replacingOccurrences(of: "T", with: " "))
                                        .font(.subheadline.monospacedDigit())
                                        .foregroundStyle(Theme.textSecondary)
                                }
                                if let t = linked {
                                    Text("目标：\(t.assignee.isEmpty ? (t.role.isEmpty ? "-" : "角色:\(t.role)") : store.displayName(for: t.assignee)) · ID: \(t.id)")
                                        .font(.subheadline)
                                        .foregroundStyle(Theme.textSecondary)
                                }
                                HStack(spacing: 8) {
                                    TextField("审批备注（可选）", text: Binding(
                                        get: { store.approvalNotes[appr.id] ?? "" },
                                        set: { store.approvalNotes[appr.id] = $0 }
                                    ))
                                    .textFieldStyle(.roundedBorder)
                                    .font(.callout)

                                    Button {
                                        store.decideApproval(id: appr.id, approve: false)
                                    } label: {
                                        Text("驳回")
                                            .font(.system(.callout, weight: .semibold))
                                            .foregroundStyle(Theme.danger)
                                            .padding(.horizontal, 12)
                                            .padding(.vertical, 5)
                                            .background(Theme.danger.opacity(0.12))
                                            .clipShape(Capsule())
                                    }
                                    .buttonStyle(.plain)

                                    Button {
                                        store.decideApproval(id: appr.id, approve: true)
                                    } label: {
                                        Text("批准执行")
                                            .font(.system(.callout, weight: .semibold))
                                            .foregroundStyle(.white)
                                            .padding(.horizontal, 14)
                                            .padding(.vertical, 5)
                                            .background(Theme.positive)
                                            .clipShape(Capsule())
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                            .padding(12)
                            .background(Theme.cardElevated.opacity(0.65))
                            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                        }
                    }
                    .plushCard()
                }

                HStack(spacing: 8) {
                    ForEach([
                        ("all", "全部"),
                        ("active", "进行中"),
                        ("waiting_approval", "待审批"),
                        ("succeeded", "已完成"),
                        ("failed", "失败/取消")
                    ], id: \.0) { f in
                        let active = (store.taskFilter == f.0)
                        Button { store.taskFilter = f.0 } label: {
                            Text(f.1)
                                .font(.callout)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 5)
                                .background(active ? Theme.accent : Theme.cardBg)
                                .foregroundStyle(active ? .white : Theme.textPrimary)
                                .clipShape(Capsule())
                                .overlay(Capsule().strokeBorder(active ? Color.clear : Theme.hairline, lineWidth: 0.75))
                        }
                        .buttonStyle(.plain)
                    }
                    Spacer()
                    Text("共 \(filteredTasks.count) 条")
                        .font(.subheadline.monospacedDigit())
                        .foregroundStyle(Theme.textSecondary)
                    Menu {
                        Button("清理 7 天前已完结任务") { store.cleanupTasks(days: 7) }
                        Button("清理全部已完成/失败/取消任务", role: .destructive) { store.cleanupTasks(days: 0) }
                    } label: {
                        Label("清理历史", systemImage: "trash")
                            .font(.system(.subheadline, weight: .medium))
                            .foregroundStyle(Theme.textSecondary)
                            .padding(.horizontal, 9)
                            .padding(.vertical, 4)
                            .background(Theme.cardBg)
                            .clipShape(Capsule())
                            .overlay(Capsule().strokeBorder(Theme.hairline, lineWidth: 0.75))
                    }
                    .menuStyle(.borderlessButton)
                    .fixedSize()
                }

                HStack(spacing: 8) {
                    Image(systemName: "magnifyingglass")
                        .font(.callout)
                        .foregroundStyle(Theme.textSecondary)
                    TextField("搜索任务标题、结果或 ID...", text: $store.taskSearchText)
                        .textFieldStyle(.plain)
                        .font(.callout)
                    if !store.taskSearchText.isEmpty {
                        Button {
                            store.taskSearchText = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(.callout)
                                .foregroundStyle(Theme.textSecondary)
                                .frame(minWidth: 28, minHeight: 28)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("清空搜索关键词")
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 7)
                .background(Theme.cardBg)
                .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.75))

                VStack(alignment: .leading, spacing: 12) {
                    HStack {
                        Label("定时计划", systemImage: "calendar.badge.clock")
                            .font(.system(.headline, weight: .semibold))
                            .foregroundStyle(Theme.textPrimary)
                        if !store.schedules.isEmpty {
                            Text("\(store.schedules.count)")
                                .font(.system(.subheadline, weight: .semibold).monospacedDigit())
                                .padding(.horizontal, 7)
                                .padding(.vertical, 2)
                                .background(Theme.accent.opacity(0.14))
                                .foregroundStyle(Theme.accent)
                                .clipShape(Capsule())
                        }
                        if !store.schedulerAvailable {
                            Text("未加载调度器")
                                .font(.subheadline)
                                .foregroundStyle(Theme.warning)
                        }
                        Spacer()
                        Button {
                            store.openNewSchedule()
                        } label: {
                            Label("新建定时", systemImage: "plus")
                                .font(.system(.callout, weight: .semibold))
                                .foregroundStyle(Theme.accent)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 5)
                                .background(Theme.accent.opacity(0.12))
                                .clipShape(Capsule())
                        }
                        .buttonStyle(.plain)
                    }

                    if store.schedules.isEmpty {
                        Text("暂无定时计划，点击右上角「新建定时」可按每天、工作日、每周或固定间隔自动派发任务。")
                            .font(.callout)
                            .foregroundStyle(Theme.textSecondary)
                    } else {
                        ForEach(store.schedules) { sched in
                            HStack(spacing: 12) {
                                Toggle("", isOn: Binding(
                                    get: { sched.enabled },
                                    set: { store.toggleSchedule(id: sched.id, enabled: $0) }
                                ))
                                .toggleStyle(.switch)
                                .labelsHidden()
                                .controlSize(.small)

                                VStack(alignment: .leading, spacing: 3) {
                                    HStack(spacing: 6) {
                                        Text(sched.name)
                                            .font(.system(.body, weight: .semibold))
                                            .foregroundStyle(sched.enabled ? Theme.textPrimary : Theme.textSecondary)
                                        if let tmpl = sched.workflow_template, !tmpl.isEmpty {
                                            Text(tmpl == "fanin_audit" ? "工作流 · 双模型汇总" : "工作流 · 3步串联")
                                                .font(.system(.caption, weight: .semibold))
                                                .padding(.horizontal, 6)
                                                .padding(.vertical, 2)
                                                .background(Theme.accent.opacity(0.14))
                                                .foregroundStyle(Theme.accent)
                                                .clipShape(Capsule())
                                        }
                                    }
                                    HStack(spacing: 8) {
                                        Text(humanScheduleRule(sched))
                                            .font(.system(.subheadline, weight: .medium))
                                            .foregroundStyle(Theme.accent)
                                        if let next = sched.next_run_at, !next.isEmpty, sched.enabled {
                                            Text("下次 \(String(next.prefix(16)).replacingOccurrences(of: "T", with: " "))")
                                                .font(.subheadline.monospacedDigit())
                                                .foregroundStyle(Theme.textSecondary)
                                        } else if !sched.enabled {
                                            Text("已暂停")
                                                .font(.subheadline)
                                                .foregroundStyle(Theme.textSecondary)
                                        }
                                    }
                                }
                                Spacer()
                                Button {
                                    store.openEditSchedule(sched)
                                } label: {
                                    Image(systemName: "pencil")
                                        .font(.subheadline)
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.mini)
                                .help("编辑定时计划")
                                .accessibilityLabel("编辑定时计划")

                                Button {
                                    store.runScheduleNow(id: sched.id)
                                } label: {
                                    Image(systemName: "play.fill")
                                        .font(.subheadline)
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.mini)
                                .help("立即执行一次")
                                .accessibilityLabel("立即执行一次")

                                Button(role: .destructive) {
                                    store.deleteSchedule(id: sched.id)
                                } label: {
                                    Image(systemName: "trash")
                                        .font(.subheadline)
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.mini)
                                .help("删除定时计划")
                                .accessibilityLabel("删除定时计划")
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 9)
                            .background(Theme.cardElevated.opacity(0.6))
                            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                        }
                    }
                }
                .plushCard(cornerRadius: 18, padding: 16)

                if filteredTasks.isEmpty {
                    VStack(spacing: 8) {
                        Image(systemName: "checklist").font(.largeTitle).foregroundStyle(Theme.textSecondary)
                        Text("暂无符合条件的任务")
                            .font(.system(.body, weight: .medium))
                            .foregroundStyle(Theme.textSecondary)
                        Text("点击右上角「新建任务」即可按角色或指定节点派发异步任务。")
                            .font(.callout)
                            .foregroundStyle(Theme.textSecondary.opacity(0.8))
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 40)
                    .plushCard()
                } else {
                    ForEach(filteredTasks) { task in
                        let meta = statusMeta(task.status)
                        VStack(alignment: .leading, spacing: 8) {
                            HStack(spacing: 8) {
                                Text(meta.label)
                                    .font(.system(.subheadline, weight: .semibold))
                                    .foregroundStyle(meta.color)
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 2.5)
                                    .background(meta.color.opacity(0.14))
                                    .clipShape(Capsule())
                                Text(task.title)
                                    .font(.system(.headline, weight: .semibold))
                                    .foregroundStyle(Theme.textPrimary)
                                    .lineLimit(1)
                                Spacer()
                                Text(String(task.created_at.prefix(19)).replacingOccurrences(of: "T", with: " "))
                                    .font(.subheadline.monospacedDigit())
                                    .foregroundStyle(Theme.textSecondary)
                            }

                            HStack(spacing: 12) {
                                let targetText = !task.assignee.isEmpty
                                    ? store.displayName(for: task.assignee)
                                    : (!task.role.isEmpty ? "角色: \(task.role)" : "未指定")
                                Text("目标：\(targetText)")
                                Text("尝试：\(task.attempt)/\(task.max_attempts)")
                                if let deps = task.dependencies, !deps.isEmpty {
                                    Text("上游 \(deps.count)").foregroundStyle(Theme.accent)
                                }
                                if let children = task.dependents, !children.isEmpty {
                                    Text("下游 \(children.count)").foregroundStyle(Theme.positive)
                                }
                                if task.require_approval {
                                    Text("含审批门控").foregroundStyle(Theme.warning)
                                }
                                Spacer()
                                Button("详情") { store.openTaskDetail(task) }
                                    .buttonStyle(.bordered).controlSize(.mini)
                                if ["pending", "queued", "running", "retry_wait"].contains(task.status) {
                                    Button("暂停") { store.taskAction(id: task.id, action: "pause") }
                                        .buttonStyle(.bordered).controlSize(.mini)
                                }
                                if task.status == "paused" {
                                    Button("恢复") { store.taskAction(id: task.id, action: "resume") }
                                        .buttonStyle(.borderedProminent).controlSize(.mini)
                                }
                                if ["failed", "cancelled"].contains(task.status) {
                                    Button("重跑") { store.taskAction(id: task.id, action: "retry") }
                                        .buttonStyle(.borderedProminent).controlSize(.mini)
                                }
                                if !["succeeded", "cancelled"].contains(task.status) {
                                    Button("取消") { store.taskAction(id: task.id, action: "cancel") }
                                        .buttonStyle(.bordered).controlSize(.mini)
                                }
                            }
                            .font(.subheadline)
                            .foregroundStyle(Theme.textSecondary)

                            if let err = task.error, !err.isEmpty {
                                Text("错误：\(err)")
                                    .font(.callout)
                                    .foregroundStyle(Theme.danger)
                                    .lineLimit(2)
                            } else {
                                let preview = extractResultPreview(task.result)
                                if !preview.isEmpty {
                                    Text(preview)
                                        .font(.callout)
                                        .foregroundStyle(Theme.textSecondary)
                                        .lineLimit(2)
                                }
                            }
                        }
                        .plushCard(cornerRadius: 18, padding: 15)
                    }
                }
            }
            .frame(maxWidth: 740, alignment: .leading)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 28)
            .padding(.vertical, 26)
        }
    }
}

struct TaskStatPill: View {
    let title: String
    let value: String
    let color: Color

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.subheadline)
                .foregroundStyle(Theme.textSecondary)
            Text(value)
                .font(.system(.title2, design: .rounded, weight: .bold).monospacedDigit())
                .foregroundStyle(color)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .plushCard(cornerRadius: 16, padding: 14)
    }
}

struct TaskDetailSheet: View {
    @ObservedObject var store: CommsStore
    let task: TaskItem
    @Environment(\.dismiss) private var dismiss

    var latestTask: TaskItem {
        let activeId = store.selectedTask?.id ?? task.id
        return store.tasks.first(where: { $0.id == activeId }) ?? store.selectedTask ?? task
    }

    func fullResultText(_ raw: String?) -> String {
        guard let raw = raw, !raw.isEmpty else { return "" }
        if let data = raw.data(using: .utf8),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            for key in ["reply", "response", "content", "text", "summary", "output"] {
                if let val = obj[key] as? String, !val.isEmpty {
                    return val
                }
            }
        }
        return raw
    }

    var body: some View {
        let t = latestTask
        let resultText = fullResultText(t.result)
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(t.title)
                        .font(.system(.title3, weight: .bold))
                        .foregroundStyle(Theme.textPrimary)
                    Text(t.id)
                        .font(.system(.subheadline, design: .monospaced))
                        .foregroundStyle(Theme.textSecondary)
                        .textSelection(.enabled)
                }
                Spacer()
                Text(t.status)
                    .font(.system(.subheadline, weight: .semibold))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Theme.accent.opacity(0.14))
                    .foregroundStyle(Theme.accent)
                    .clipShape(Capsule())
            }

            HStack(spacing: 14) {
                let target = !t.assignee.isEmpty ? store.displayName(for: t.assignee) : (!t.role.isEmpty ? "角色: \(t.role)" : "未指定")
                Text("目标：\(target)")
                Text("尝试：\(t.attempt)/\(t.max_attempts)")
                Text("创建：\(String(t.created_at.prefix(19)).replacingOccurrences(of: "T", with: " "))")
            }
            .font(.callout)
            .foregroundStyle(Theme.textSecondary)

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if !(t.dependencies ?? []).isEmpty || !(t.dependents ?? []).isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            if let deps = t.dependencies, !deps.isEmpty {
                                HStack(alignment: .top, spacing: 6) {
                                    Text("上游依赖")
                                        .font(.system(.subheadline, weight: .semibold))
                                        .foregroundStyle(Theme.textSecondary)
                                        .padding(.top, 4)
                                    ScrollView(.horizontal, showsIndicators: false) {
                                        HStack(spacing: 6) {
                                            ForEach(deps, id: \.self) { depId in
                                                let title = store.tasks.first(where: { $0.id == depId })?.title ?? depId
                                                Button {
                                                    store.openTaskById(depId)
                                                } label: {
                                                    Label(title, systemImage: "arrow.up.left")
                                                        .font(.system(.subheadline, weight: .medium))
                                                        .lineLimit(1)
                                                        .padding(.horizontal, 9)
                                                        .padding(.vertical, 4)
                                                        .background(Theme.accent.opacity(0.12))
                                                        .foregroundStyle(Theme.accent)
                                                        .clipShape(Capsule())
                                                }
                                                .buttonStyle(.plain)
                                            }
                                        }
                                    }
                                }
                            }
                            if let children = t.dependents, !children.isEmpty {
                                HStack(alignment: .top, spacing: 6) {
                                    Text("下游任务")
                                        .font(.system(.subheadline, weight: .semibold))
                                        .foregroundStyle(Theme.textSecondary)
                                        .padding(.top, 4)
                                    ScrollView(.horizontal, showsIndicators: false) {
                                        HStack(spacing: 6) {
                                            ForEach(children, id: \.self) { childId in
                                                let title = store.tasks.first(where: { $0.id == childId })?.title ?? childId
                                                Button {
                                                    store.openTaskById(childId)
                                                } label: {
                                                    Label(title, systemImage: "arrow.down.right")
                                                        .font(.system(.subheadline, weight: .medium))
                                                        .lineLimit(1)
                                                        .padding(.horizontal, 9)
                                                        .padding(.vertical, 4)
                                                        .background(Theme.positive.opacity(0.12))
                                                        .foregroundStyle(Theme.positive)
                                                        .clipShape(Capsule())
                                                }
                                                .buttonStyle(.plain)
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        .padding(10)
                        .background(Theme.textSecondary.opacity(0.06))
                        .clipShape(RoundedRectangle(cornerRadius: 10))
                    }

                    if let err = t.error, !err.isEmpty {
                        VStack(alignment: .leading, spacing: 6) {
                            Text("错误信息")
                                .font(.system(.body, weight: .semibold))
                                .foregroundStyle(Theme.danger)
                            Text(err)
                                .font(.system(.callout, design: .monospaced))
                                .foregroundStyle(Theme.danger)
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(10)
                                .background(Theme.danger.opacity(0.08))
                                .clipShape(RoundedRectangle(cornerRadius: 10))
                        }
                    }

                    if !resultText.isEmpty {
                        VStack(alignment: .leading, spacing: 6) {
                            HStack {
                                Text("执行结果")
                                    .font(.system(.body, weight: .semibold))
                                    .foregroundStyle(Theme.textPrimary)
                                Spacer()
                                Button("复制结果") {
                                    NSPasteboard.general.clearContents()
                                    NSPasteboard.general.setString(resultText, forType: .string)
                                    store.showToast("已复制任务结果")
                                }
                                .buttonStyle(.bordered).controlSize(.mini)
                            }
                            MarkdownText(text: resultText, fontSize: 12.5, color: Theme.textPrimary)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(10)
                                .background(Theme.textSecondary.opacity(0.08))
                                .clipShape(RoundedRectangle(cornerRadius: 10))
                        }
                    }

                    VStack(alignment: .leading, spacing: 6) {
                        Text("产出文件 (\(store.selectedTaskArtifacts.count))")
                            .font(.system(.body, weight: .semibold))
                            .foregroundStyle(Theme.textPrimary)
                        if store.loadingTaskDetail {
                            ProgressView().controlSize(.small)
                        } else if store.selectedTaskArtifacts.isEmpty {
                            Text("暂无记录的产出文件")
                                .font(.callout)
                                .foregroundStyle(Theme.textSecondary)
                        } else {
                            ForEach(store.selectedTaskArtifacts) { art in
                                HStack(spacing: 8) {
                                    Image(systemName: "doc.text")
                                        .foregroundStyle(Theme.accent)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(URL(fileURLWithPath: art.path).lastPathComponent)
                                            .font(.system(.callout, weight: .medium))
                                            .foregroundStyle(Theme.textPrimary)
                                        Text(art.path)
                                            .font(.system(.caption, design: .monospaced))
                                            .foregroundStyle(Theme.textSecondary)
                                            .lineLimit(1)
                                    }
                                    Spacer()
                                    Button("打开") {
                                        NSWorkspace.shared.open(URL(fileURLWithPath: art.path))
                                    }
                                    .buttonStyle(.bordered).controlSize(.mini)
                                }
                                .padding(8)
                                .background(Theme.textSecondary.opacity(0.06))
                                .clipShape(RoundedRectangle(cornerRadius: 8))
                            }
                        }
                    }

                    VStack(alignment: .leading, spacing: 6) {
                        Text("生命周期日志 (\(store.selectedTaskEvents.count))")
                            .font(.system(.body, weight: .semibold))
                            .foregroundStyle(Theme.textPrimary)
                        if store.loadingTaskDetail {
                            ProgressView().controlSize(.small)
                        } else if store.selectedTaskEvents.isEmpty {
                            Text("暂无事件记录")
                                .font(.callout)
                                .foregroundStyle(Theme.textSecondary)
                        } else {
                            ForEach(store.selectedTaskEvents) { evt in
                                HStack(spacing: 8) {
                                    Text(String(evt.created_at.prefix(19)).replacingOccurrences(of: "T", with: " "))
                                        .font(.system(.subheadline, design: .monospaced))
                                        .foregroundStyle(Theme.textSecondary)
                                    Text(evt.event_type)
                                        .font(.system(.subheadline, weight: .medium))
                                        .foregroundStyle(Theme.textPrimary)
                                    if let to = evt.to_status, !to.isEmpty {
                                        let from = evt.from_status ?? "-"
                                        Text("\(from) -> \(to)")
                                            .font(.system(.subheadline, design: .monospaced))
                                            .foregroundStyle(Theme.accent)
                                    }
                                    Spacer()
                                }
                                .padding(.vertical, 2)
                            }
                        }
                    }
                }
            }

            HStack(spacing: 8) {
                Button("刷新") {
                    store.refresh()
                    store.openTaskDetail(t)
                }
                .buttonStyle(.bordered)
                if ["pending", "queued", "running", "retry_wait"].contains(t.status) {
                    Button("暂停") {
                        store.taskAction(id: t.id, action: "pause") { store.openTaskDetail(t) }
                    }
                    .buttonStyle(.bordered)
                }
                if t.status == "paused" {
                    Button("恢复") {
                        store.taskAction(id: t.id, action: "resume") { store.openTaskDetail(t) }
                    }
                    .buttonStyle(.borderedProminent)
                }
                if ["failed", "cancelled"].contains(t.status) {
                    Button("重跑任务") {
                        store.taskAction(id: t.id, action: "retry") { store.openTaskDetail(t) }
                    }
                    .buttonStyle(.borderedProminent)
                }
                if !["succeeded", "cancelled"].contains(t.status) {
                    Button("取消", role: .destructive) {
                        store.taskAction(id: t.id, action: "cancel") { store.openTaskDetail(t) }
                    }
                    .buttonStyle(.bordered)
                }
                Spacer()
                Button("关闭") {
                    store.selectedTask = nil
                    dismiss()
                }
                .buttonStyle(.borderedProminent)
            }
        }
        .padding(20)
        .frame(width: 620, height: 540)
    }
}

func humanScheduleRule(_ sched: ScheduleItem) -> String {
    if sched.trigger_type == "interval" {
        let mins = max(1, sched.interval_seconds / 60)
        return mins >= 60 && mins % 60 == 0 ? "每 \(mins / 60) 小时" : "每 \(mins) 分钟"
    }
    let parts = sched.cron_expr.split(separator: " ").map(String.init)
    if parts.count == 5,
       let min = Int(parts[0]),
       let hour = Int(parts[1]) {
        let hhmm = String(format: "%02d:%02d", hour, min)
        let dow = parts[4]
        if dow == "*" {
            return "每天 \(hhmm)"
        } else if dow == "1-5" {
            return "每个工作日 \(hhmm)"
        } else {
            let map = ["0": "日", "1": "一", "2": "二", "3": "三", "4": "四", "5": "五", "6": "六", "7": "日"]
            let names = dow.split(separator: ",").compactMap { map[String($0)] }
            if !names.isEmpty {
                return "每周\(names.joined(separator: "、")) \(hhmm)"
            }
        }
    }
    return sched.cron_expr
}

struct NewScheduleSheet: View {
    @ObservedObject var store: CommsStore
    @Environment(\.dismiss) private var dismiss

    private let roleOptions: [(id: String, label: String)] = [
        ("role:preprocess_primary", "预处理（主节点自动路由）"),
        ("role:build_primary", "研发/编码（主节点自动路由）"),
        ("role:audit_primary", "独立复核（主节点自动路由）"),
        ("role:design_primary", "方案设计（主节点自动路由）"),
        ("role:boss_reply_assistant", "用户回复助手")
    ]

    private let weekdayItems: [(id: Int, label: String)] = [
        (1, "一"), (2, "二"), (3, "三"), (4, "四"), (5, "五"), (6, "六"), (0, "日")
    ]

    private let intervalPresets: [(mins: Int, label: String)] = [
        (15, "15 分钟"), (30, "30 分钟"), (60, "1 小时"), (120, "2 小时"), (360, "6 小时"), (720, "12 小时")
    ]

    var body: some View {
        let preview = store.computedSchedulePayload().preview
        VStack(alignment: .leading, spacing: 18) {
            HStack {
                Label(store.editingScheduleId == nil ? "新建定时计划" : "编辑定时计划", systemImage: "calendar.badge.clock")
                    .font(.system(.title3, weight: .bold))
                    .foregroundStyle(Theme.textPrimary)
                Spacer()
                Text(preview)
                    .font(.system(.callout, weight: .semibold))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Theme.accent.opacity(0.14))
                    .foregroundStyle(Theme.accent)
                    .clipShape(Capsule())
            }

            VStack(alignment: .leading, spacing: 10) {
                Text("1. 计划内容")
                    .font(.system(.callout, weight: .semibold))
                    .foregroundStyle(Theme.textSecondary)
                TextField("计划名称（例如：早盘前行情摘要）", text: $store.newSchedName)
                    .textFieldStyle(.roundedBorder)
                TextField("执行指令 Prompt（留空则按计划名称执行）", text: $store.newSchedPrompt, axis: .vertical)
                    .textFieldStyle(.roundedBorder)
                    .lineLimit(2...4)
            }

            VStack(alignment: .leading, spacing: 12) {
                Text("2. 执行频率与时间")
                    .font(.system(.callout, weight: .semibold))
                    .foregroundStyle(Theme.textSecondary)
                Picker("", selection: $store.newSchedFreqMode) {
                    Text("每天").tag("daily")
                    Text("工作日").tag("workdays")
                    Text("每周").tag("weekly")
                    Text("每隔").tag("interval")
                }
                .pickerStyle(.segmented)

                if store.newSchedFreqMode == "interval" {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack(spacing: 8) {
                            ForEach(intervalPresets, id: \.mins) { preset in
                                let active = (store.newSchedIntervalMinutes == preset.mins)
                                Button {
                                    store.newSchedIntervalMinutes = preset.mins
                                } label: {
                                    Text(preset.label)
                                        .font(.callout)
                                        .padding(.horizontal, 11)
                                        .padding(.vertical, 6)
                                        .background(active ? Theme.accent : Theme.cardElevated)
                                        .foregroundStyle(active ? .white : Theme.textPrimary)
                                        .clipShape(Capsule())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        Stepper("自定义间隔：每 \(store.newSchedIntervalMinutes) 分钟", value: $store.newSchedIntervalMinutes, in: 5...1440, step: 5)
                            .font(.callout)
                    }
                } else {
                    HStack(spacing: 16) {
                        Text("触发时间")
                            .font(.body)
                            .foregroundStyle(Theme.textPrimary)
                        DatePicker("", selection: $store.newSchedTime, displayedComponents: .hourAndMinute)
                            .labelsHidden()
                            .datePickerStyle(.field)
                        Spacer()
                    }
                    if store.newSchedFreqMode == "weekly" {
                        HStack(spacing: 8) {
                            Text("重复星期")
                                .font(.callout)
                                .foregroundStyle(Theme.textSecondary)
                            ForEach(weekdayItems, id: \.id) { day in
                                let active = store.newSchedWeekdays.contains(day.id)
                                Button {
                                    if active && store.newSchedWeekdays.count > 1 {
                                        store.newSchedWeekdays.remove(day.id)
                                    } else {
                                        store.newSchedWeekdays.insert(day.id)
                                    }
                                } label: {
                                    Text(day.label)
                                        .font(.system(.callout, weight: .semibold))
                                        .frame(width: 28, height: 28)
                                        .background(active ? Theme.accent : Theme.cardElevated)
                                        .foregroundStyle(active ? .white : Theme.textPrimary)
                                        .clipShape(Circle())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                }
            }
            .padding(14)
            .background(Theme.textSecondary.opacity(0.06))
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))

            VStack(alignment: .leading, spacing: 10) {
                Text("3. 触发内容（单任务或工作流模板）")
                    .font(.system(.callout, weight: .semibold))
                    .foregroundStyle(Theme.textSecondary)
                Picker("", selection: Binding(
                    get: { store.newSchedWorkflowTemplate.isEmpty ? "single" : "workflow" },
                    set: { mode in
                        if mode == "single" {
                            store.newSchedWorkflowTemplate = ""
                        } else if store.newSchedWorkflowTemplate.isEmpty {
                            store.newSchedWorkflowTemplate = "fanin_audit"
                        }
                    }
                )) {
                    Text("单个任务").tag("single")
                    Text("工作流模板").tag("workflow")
                }
                .pickerStyle(.segmented)

                if store.newSchedWorkflowTemplate.isEmpty {
                    Picker("执行目标", selection: $store.newSchedTarget) {
                        Section("自动角色路由") {
                            ForEach(roleOptions, id: \.id) { opt in
                                Text(opt.label).tag(opt.id)
                            }
                        }
                        if let agents = store.snapshot?.agents, !agents.isEmpty {
                            Section("指定执行节点") {
                                ForEach(agents) { a in
                                    Text("节点 · \(a.display_name) (\(a.id))").tag("agent:\(a.id)")
                                }
                            }
                        }
                    }
                } else {
                    Picker("工作流模板", selection: $store.newSchedWorkflowTemplate) {
                        Text("双模型并行 → 汇总结论 (3任务)").tag("fanin_audit")
                        Text("预处理 → 方案生成 → 复核定稿 (3任务)").tag("three_hop")
                    }
                }

                Toggle(store.newSchedWorkflowTemplate.isEmpty ? "执行前需人工审批" : "最终汇总/复核前需人工审批", isOn: $store.newSchedRequireApproval)
                    .toggleStyle(.switch)
                    .controlSize(.small)
                    .font(.callout)
            }

            HStack {
                Button("取消") {
                    store.showNewScheduleSheet = false
                    dismiss()
                }
                .buttonStyle(.bordered)
                Spacer()
                Button(store.editingScheduleId == nil ? "保存并启用" : "保存修改") {
                    store.createSchedule()
                }
                .buttonStyle(.borderedProminent)
                .disabled(store.newSchedName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(22)
        .frame(width: 500)
    }
}

struct WorkflowTemplateSheet: View {
    @ObservedObject var store: CommsStore
    @Environment(\.dismiss) private var dismiss

    private let templates: [(id: String, title: String, desc: String, icon: String)] = [
        ("fanin_audit", "双模型并行 → 汇总结论", "研发视角 + 方案视角同时跑，全部完成后由复核节点汇总输出最终结论（3 个任务）", "arrow.triangle.merge"),
        ("three_hop", "预处理 → 方案生成 → 复核定稿", "依次接力执行：先提炼要点，再生成方案，最后独立复核把关（3 个任务）", "arrow.right.circle")
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Label("一键派发工作流模板", systemImage: "point.3.connected.trianglepath.dotted")
                .font(.system(.title3, weight: .bold))
                .foregroundStyle(Theme.textPrimary)

            VStack(alignment: .leading, spacing: 8) {
                Text("1. 选择协作模板")
                    .font(.system(.callout, weight: .semibold))
                    .foregroundStyle(Theme.textSecondary)
                ForEach(templates, id: \.id) { tmpl in
                    let active = (store.workflowTemplateId == tmpl.id)
                    Button {
                        store.workflowTemplateId = tmpl.id
                    } label: {
                        HStack(spacing: 12) {
                            Image(systemName: tmpl.icon)
                                .font(.system(.title3, weight: .semibold))
                                .foregroundStyle(active ? Theme.accent : Theme.textSecondary)
                                .frame(width: 28)
                            VStack(alignment: .leading, spacing: 3) {
                                Text(tmpl.title)
                                    .font(.system(.body, weight: .semibold))
                                    .foregroundStyle(Theme.textPrimary)
                                Text(tmpl.desc)
                                    .font(.subheadline)
                                    .foregroundStyle(Theme.textSecondary)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            Spacer()
                            Image(systemName: active ? "checkmark.circle.fill" : "circle")
                                .foregroundStyle(active ? Theme.accent : Theme.textSecondary)
                        }
                        .padding(12)
                        .background(active ? Theme.accent.opacity(0.10) : Theme.textSecondary.opacity(0.06))
                        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(active ? Theme.accent.opacity(0.5) : Color.clear, lineWidth: 1))
                    }
                    .buttonStyle(.plain)
                }
            }

            VStack(alignment: .leading, spacing: 8) {
                Text("2. 输入任务主题或需求")
                    .font(.system(.callout, weight: .semibold))
                    .foregroundStyle(Theme.textSecondary)
                TextField("例如：评估某新模块是否值得独立拆仓", text: $store.workflowTopic, axis: .vertical)
                    .textFieldStyle(.roundedBorder)
                    .lineLimit(2...4)
                Toggle("最终汇总/复核前需人工审批", isOn: $store.workflowFinalApproval)
                    .toggleStyle(.switch)
                    .controlSize(.small)
                    .font(.callout)
            }

            HStack {
                Button("取消") {
                    store.showWorkflowSheet = false
                    dismiss()
                }
                .buttonStyle(.bordered)
                Spacer()
                Button("一键派发整条链路") {
                    store.dispatchWorkflow()
                    dismiss()
                }
                .buttonStyle(.borderedProminent)
                .disabled(store.workflowTopic.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(22)
        .frame(width: 520)
    }
}

// MARK: - Tab 4: Unified Notify Center (Bark + iMessage + Timeline + Direct Send)

struct NotifyTabView: View {
    @ObservedObject var store: CommsStore

    var filteredTimeline: [TimelineItem] {
        let all = store.snapshot?.notify.timeline ?? []
        switch store.notifyFilter {
        case "ai_chat": return all.filter { ($0.direction == "out" && $0.kind == "app_chat") || ($0.direction == "in" && $0.kind == "reply") }
        case "in":      return all.filter { $0.direction == "in" }
        case "out":     return all.filter { $0.direction == "out" }
        case "pending": return all.filter { $0.pending }
        default:        return all
        }
    }

    var targetOptions: [(id: String, name: String)] {
        var out: [(String, String)] = []
        for a in (store.snapshot?.agents ?? []) {
            out.append((a.id, a.display_name))
        }
        if out.isEmpty {
            out = [("desktop_a", "桌面节点 A"), ("desktop_b", "桌面节点 B")]
        }
        return out
    }

    var body: some View {
        VStack(spacing: 0) {
            // Centered Header + Liquid Glass Segmented Switch
            HStack {
                Text("消息与通知")
                    .font(.system(.title2, weight: .bold))
                    .foregroundStyle(Theme.textPrimary)
                Spacer()
                NativeGlassGroup(spacing: 4) {
                    HStack(spacing: 3) {
                        ForEach([("timeline", "消息记录"), ("settings", "通道与规则")], id: \.0) { item in
                            let active = (store.notifySubTab == item.0)
                            Button { store.notifySubTab = item.0 } label: {
                                Text(item.1)
                                    .font(.callout)
                                    .foregroundStyle(active ? Theme.textPrimary : Theme.textSecondary)
                                    .padding(.horizontal, 14)
                                    .padding(.vertical, 6)
                                    .background(active ? Theme.cardBg : Color.clear)
                                    .clipShape(Capsule())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(3)
                    .nativeGlassCapsule(interactive: false)
                }
            }
            .frame(maxWidth: 740)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 28)
            .padding(.top, 24)
            .padding(.bottom, 14)

            if store.notifySubTab == "timeline" {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        // Filter Capsules + One-Click Clear
                        HStack(spacing: 8) {
                            ForEach([("all", "全部"), ("ai_chat", "AI 对话"), ("in", "AI 发给我"), ("out", "我发给 AI"), ("pending", "待拍板")], id: \.0) { f in
                                let active = (store.notifyFilter == f.0)
                                Button { store.notifyFilter = f.0 } label: {
                                    Text(f.1)
                                        .font(.callout)
                                        .padding(.horizontal, 12)
                                        .padding(.vertical, 5)
                                        .background(active ? Theme.accent : Theme.cardBg)
                                        .foregroundStyle(active ? .white : Theme.textPrimary)
                                        .clipShape(Capsule())
                                        .overlay(Capsule().strokeBorder(active ? Color.clear : Theme.hairline, lineWidth: 0.75))
                                }
                                .buttonStyle(.plain)
                            }
                            Spacer()
                            Button {
                                store.showClearNotifyConfirm = true
                            } label: {
                                Label("一键清除", systemImage: "trash")
                                    .font(.system(.callout, weight: .medium))
                                    .foregroundStyle(filteredTimeline.isEmpty ? Theme.textSecondary.opacity(0.45) : Theme.danger)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 5)
                                    .background(filteredTimeline.isEmpty ? Theme.cardBg : Theme.danger.opacity(0.10))
                                    .clipShape(Capsule())
                                    .overlay(Capsule().strokeBorder(filteredTimeline.isEmpty ? Theme.hairline : Theme.danger.opacity(0.25), lineWidth: 0.75))
                            }
                            .buttonStyle(.plain)
                            .disabled(filteredTimeline.isEmpty)
                        }
                        .confirmationDialog(
                            store.notifyFilter == "all" ? "确定要一键清空全部消息记录吗？" : "确定要清除当前筛选的 \(filteredTimeline.count) 条消息吗？",
                            isPresented: $store.showClearNotifyConfirm,
                            titleVisibility: .visible
                        ) {
                            Button("确认清除", role: .destructive) {
                                store.clearTimeline(filter: store.notifyFilter)
                            }
                            Button("取消", role: .cancel) {}
                        } message: {
                            Text("清除后无法恢复。")
                        }

                        if let tgt = store.pendingChatTarget, ["all", "ai_chat", "in"].contains(store.notifyFilter) {
                            HStack(spacing: 10) {
                                ProgressView()
                                    .controlSize(.small)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("\(store.displayName(for: tgt)) 正在思考回复...")
                                        .font(.system(.body, weight: .semibold))
                                        .foregroundStyle(Theme.textPrimary)
                                    if let q = store.pendingChatText, !q.isEmpty {
                                        Text(q)
                                            .font(.subheadline)
                                            .foregroundStyle(Theme.textSecondary)
                                            .lineLimit(1)
                                    }
                                }
                                Spacer()
                                Button("取消等待") {
                                    store.stopFastPoll()
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.mini)
                            }
                            .plushCard(cornerRadius: 16, padding: 14)
                        }

                        if filteredTimeline.isEmpty && store.pendingChatTarget == nil {
                            VStack(spacing: 8) {
                                Image(systemName: "tray").font(.largeTitle).foregroundStyle(Theme.textSecondary)
                                Text("暂无消息记录")
                                    .font(.system(.body, weight: .medium))
                                    .foregroundStyle(Theme.textSecondary)
                                Text("在下方选择目标 AI 直接发送消息，或在「通道与规则」中测试 Bark / iMessage 推送。")
                                    .font(.callout)
                                    .foregroundStyle(Theme.textSecondary.opacity(0.8))
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 44)
                            .plushCard()
                        } else {
                            ForEach(filteredTimeline) { item in
                                VStack(alignment: .leading, spacing: 8) {
                                    HStack(spacing: 8) {
                                        let peerLabel = store.displayName(for: item.peer)
                                        Text(item.direction == "out" ? "我 → \(peerLabel)" : "\(peerLabel) → 我")
                                            .font(.system(.body, weight: .semibold))
                                            .foregroundStyle(item.direction == "out" ? Theme.accent : Theme.textPrimary)

                                        Text("via \(item.channel)")
                                            .font(.subheadline)
                                            .foregroundStyle(Theme.textSecondary)
                                            .padding(.horizontal, 7)
                                            .padding(.vertical, 2)
                                            .background(Theme.cardElevated)
                                            .clipShape(Capsule())

                                        Spacer()

                                        Text(String(item.created_at.suffix(8)))
                                            .font(.subheadline.monospacedDigit())
                                            .foregroundStyle(Theme.textSecondary)

                                        Text(item.status_label)
                                            .font(.system(.subheadline, weight: .medium))
                                            .foregroundStyle(item.pending ? Theme.warning : (item.direction == "out" ? Theme.positive : Theme.textSecondary))
                                            .padding(.horizontal, 8)
                                            .padding(.vertical, 2)
                                            .background((item.pending ? Theme.warning : (item.direction == "out" ? Theme.positive : Theme.textSecondary)).opacity(0.14))
                                            .clipShape(Capsule())

                                        Button {
                                            store.deleteTimelineItem(item)
                                        } label: {
                                            Image(systemName: "trash")
                                                .font(.subheadline)
                                                .foregroundStyle(Theme.textSecondary)
                                                .frame(width: 28, height: 28)
                                                .background(Theme.cardElevated.opacity(0.8))
                                                .clipShape(Circle())
                                        }
                                        .buttonStyle(.plain)
                                        .help("删除这条消息")
                                        .accessibilityLabel("删除这条消息")
                                    }

                                    if !item.title.isEmpty {
                                        Text(item.title)
                                            .font(.system(.body, weight: .medium))
                                            .foregroundStyle(Theme.textPrimary)
                                    }
                                    if !item.body.isEmpty {
                                        MarkdownText(text: item.body, fontSize: 13, color: Theme.textSecondary)
                                    }

                                    if item.pending && item.direction == "in" {
                                        HStack {
                                            Spacer()
                                            Button {
                                                store.ackMessage(item.raw_id)
                                            } label: {
                                                Text("标为已处理")
                                                    .font(.system(.subheadline, weight: .medium))
                                                    .foregroundStyle(Theme.accent)
                                                    .padding(.horizontal, 10)
                                                    .padding(.vertical, 4)
                                                    .background(Theme.accent.opacity(0.12))
                                                    .clipShape(Capsule())
                                            }
                                            .buttonStyle(.plain)
                                        }
                                    }
                                }
                                .plushCard(cornerRadius: 18, padding: 16)
                            }
                        }
                    }
                    .frame(maxWidth: 740, alignment: .leading)
                    .frame(maxWidth: .infinity)
                    .padding(.horizontal, 28)
                    .padding(.bottom, 16)
                }

                // Bottom Floating Composer (Inspired by Screenshot 2 Input Bar)
                HStack(spacing: 10) {
                    Picker("", selection: $store.composeTarget) {
                        ForEach(targetOptions, id: \.id) { opt in
                            Text("发给：\(opt.name)").tag(opt.id)
                        }
                    }
                    .labelsHidden()
                    .frame(width: 150)

                    Button {
                        store.resetChatContext()
                    } label: {
                        Image(systemName: "arrow.counterclockwise")
                            .font(.system(.callout, weight: .medium))
                            .foregroundStyle(Theme.textSecondary)
                            .padding(6)
                            .background(Theme.textSecondary.opacity(0.08))
                            .clipShape(Circle())
                    }
                    .buttonStyle(.plain)
                    .help("清空多轮对话记忆，开启新话题")
                    .accessibilityLabel("清空多轮对话记忆")

                    TextField("输入指令或回复，按回车直接发给选定 AI...", text: $store.composeText)
                        .textFieldStyle(.plain)
                        .font(.body)
                        .foregroundStyle(Theme.textPrimary)
                        .disabled(store.isSendingChat)
                        .onSubmit { store.sendMessageToAgent() }

                    Button {
                        store.sendMessageToAgent()
                    } label: {
                        Image(systemName: "arrow.up")
                            .font(.system(.body, weight: .bold))
                            .foregroundStyle(.white)
                            .frame(width: 30, height: 30)
                            .background((store.isSendingChat || store.composeText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty) ? Theme.textSecondary.opacity(0.35) : Theme.accent)
                            .clipShape(Circle())
                    }
                    .buttonStyle(.plain)
                    .disabled(store.isSendingChat || store.composeText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    .help("发送消息")
                    .accessibilityLabel("发送消息")
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .background(Theme.cardBg)
                .clipShape(RoundedRectangle(cornerRadius: 22, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 1))
                .frame(maxWidth: 740)
                .padding(.horizontal, 28)
                .padding(.bottom, 20)
            } else {
                // Settings Subview (System-Settings-style Grouped Cards)
                ScrollView {
                    VStack(alignment: .leading, spacing: 18) {
                        // Bark Card
                        VStack(alignment: .leading, spacing: 14) {
                            HStack {
                                Label("Bark 手机推送", systemImage: "bell.badge")
                                    .font(.system(.headline, weight: .semibold))
                                    .foregroundStyle(Theme.textPrimary)
                                Spacer()
                                Button {
                                    store.testNotifyChannel("bark")
                                } label: {
                                    Text(store.testingNotifyChannel == "bark" ? "发送中..." : "测推送")
                                        .font(.system(.callout, weight: .medium))
                                        .foregroundStyle(Theme.accent)
                                        .padding(.horizontal, 12)
                                        .padding(.vertical, 5)
                                        .background(Theme.accent.opacity(0.12))
                                        .clipShape(Capsule())
                                }
                                .buttonStyle(.plain)
                                .disabled(store.testingNotifyChannel == "bark")

                                Toggle("", isOn: $store.barkEnabled)
                                    .toggleStyle(.switch)
                                    .controlSize(.small)
                                    .labelsHidden()
                            }
                            Divider().opacity(0.45)
                            HStack(spacing: 12) {
                                Text("Device Key").font(.body).foregroundStyle(Theme.textSecondary).frame(width: 90, alignment: .leading)
                                Group {
                                    if store.barkShowKey {
                                        TextField(store.snapshot?.notify.bark.has_key == true ? "留空保留现有 Key（\(store.snapshot!.notify.bark.masked_key)）" : "粘贴 Bark Key", text: $store.barkKeyInput)
                                    } else {
                                        SecureField(store.snapshot?.notify.bark.has_key == true ? "留空保留现有 Key（\(store.snapshot!.notify.bark.masked_key)）" : "粘贴 Bark Key", text: $store.barkKeyInput)
                                    }
                                }
                                .textFieldStyle(.roundedBorder)
                                Button { store.barkShowKey.toggle() } label: {
                                    Image(systemName: store.barkShowKey ? "eye.slash" : "eye")
                                        .foregroundStyle(Theme.textSecondary)
                                        .frame(minWidth: 28, minHeight: 28)
                                }
                                .buttonStyle(.borderless)
                                .accessibilityLabel(store.barkShowKey ? "隐藏 Bark Key" : "显示 Bark Key")
                            }
                            HStack(spacing: 12) {
                                Text("服务器与分组").font(.body).foregroundStyle(Theme.textSecondary).frame(width: 90, alignment: .leading)
                                TextField("Server", text: $store.barkServer).textFieldStyle(.roundedBorder)
                                TextField("分组", text: $store.barkGroup).textFieldStyle(.roundedBorder).frame(width: 120)
                                Picker("", selection: $store.barkSound) {
                                    Text("默认警报").tag("alarm")
                                    Text("清脆提示").tag("bell")
                                    Text("静音").tag("silence")
                                }.labelsHidden().frame(width: 105)
                            }
                        }
                        .plushCard()

                        // iMessage Card
                        VStack(alignment: .leading, spacing: 14) {
                            HStack {
                                Label("iMessage 双向消息", systemImage: "message")
                                    .font(.system(.headline, weight: .semibold))
                                    .foregroundStyle(Theme.textPrimary)
                                Spacer()
                                Button {
                                    store.testNotifyChannel("imessage")
                                } label: {
                                    Text(store.testingNotifyChannel == "imessage" ? "发送中..." : "测短信")
                                        .font(.system(.callout, weight: .medium))
                                        .foregroundStyle(Theme.accent)
                                        .padding(.horizontal, 12)
                                        .padding(.vertical, 5)
                                        .background(Theme.accent.opacity(0.12))
                                        .clipShape(Capsule())
                                }
                                .buttonStyle(.plain)
                                .disabled(store.testingNotifyChannel == "imessage")

                                Toggle("", isOn: $store.imessageEnabled)
                                    .toggleStyle(.switch)
                                    .controlSize(.small)
                                    .labelsHidden()
                            }
                            Divider().opacity(0.45)
                            HStack(spacing: 12) {
                                Text("接收账号").font(.body).foregroundStyle(Theme.textSecondary).frame(width: 90, alignment: .leading)
                                TextField("Apple ID 邮箱或手机号", text: $store.imessageRecipient).textFieldStyle(.roundedBorder)
                            }
                            HStack(spacing: 12) {
                                Text("手机回信监听").font(.body).foregroundStyle(Theme.textSecondary).frame(width: 90, alignment: .leading)
                                Toggle("读取我的 iMessage 回复并自动路由", isOn: $store.imessageReadEnabled)
                                    .font(.body)
                                Spacer()
                                let fdaOk = store.snapshot?.notify.imessage.permission_ok ?? false
                                Text(fdaOk ? "磁盘权限正常" : "需完全磁盘访问")
                                    .font(.system(.subheadline, weight: .medium))
                                    .foregroundStyle(fdaOk ? Theme.positive : Theme.warning)
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 3)
                                    .background((fdaOk ? Theme.positive : Theme.warning).opacity(0.14))
                                    .clipShape(Capsule())
                            }
                        }
                        .plushCard()

                        // Smart Routing & Quiet Hours Card
                        VStack(alignment: .leading, spacing: 14) {
                            Text("分级分流与勿扰时段")
                                .font(.system(.headline, weight: .semibold))
                                .foregroundStyle(Theme.textPrimary)
                            Divider().opacity(0.45)

                            HStack(spacing: 12) {
                                Text("普通进度 (info)").font(.body).foregroundStyle(Theme.textSecondary).frame(width: 120, alignment: .leading)
                                Picker("", selection: $store.routeInfo) {
                                    Text("仅记入时间线").tag("record")
                                    Text("Bark 推送").tag("bark")
                                    Text("iMessage").tag("imessage")
                                    Text("Bark + iMessage").tag("bark+imessage")
                                }.labelsHidden()
                            }
                            HStack(spacing: 12) {
                                Text("需拍板/预警 (warn)").font(.body).foregroundStyle(Theme.textSecondary).frame(width: 120, alignment: .leading)
                                Picker("", selection: $store.routeWarn) {
                                    Text("仅记入时间线").tag("record")
                                    Text("Bark 推送").tag("bark")
                                    Text("iMessage").tag("imessage")
                                    Text("Bark + iMessage").tag("bark+imessage")
                                }.labelsHidden()
                            }
                            HStack(spacing: 12) {
                                Text("紧急熔断 (urgent)").font(.body).foregroundStyle(Theme.textSecondary).frame(width: 120, alignment: .leading)
                                Picker("", selection: $store.routeUrgent) {
                                    Text("Bark 推送").tag("bark")
                                    Text("iMessage").tag("imessage")
                                    Text("Bark + iMessage").tag("bark+imessage")
                                }.labelsHidden()
                            }

                            Divider().opacity(0.45)

                            HStack(spacing: 12) {
                                Toggle("夜间勿扰（仅 urgent 穿透）", isOn: $store.quietEnabled)
                                    .font(.body)
                                Spacer()
                                TextField("23:00", text: $store.quietStart).textFieldStyle(.roundedBorder).frame(width: 68)
                                Text("–").foregroundStyle(Theme.textSecondary)
                                TextField("08:00", text: $store.quietEnd).textFieldStyle(.roundedBorder).frame(width: 68)
                            }
                            HStack(spacing: 16) {
                                HStack(spacing: 6) {
                                    Text("短时合并(分钟)").font(.callout).foregroundStyle(Theme.textSecondary)
                                    TextField("5", text: $store.mergeWindowMin).textFieldStyle(.roundedBorder).frame(width: 52)
                                }
                                HStack(spacing: 6) {
                                    Text("每日推送上限").font(.callout).foregroundStyle(Theme.textSecondary)
                                    TextField("40", text: $store.notifyDailyCap).textFieldStyle(.roundedBorder).frame(width: 56)
                                }
                                Spacer()
                                Button {
                                    store.saveNotifyConfig()
                                } label: {
                                    Text("保存通知设置")
                                        .font(.system(.body, weight: .semibold))
                                        .foregroundStyle(.white)
                                        .padding(.horizontal, 20)
                                        .padding(.vertical, 8)
                                        .background(Theme.accent)
                                        .clipShape(Capsule())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                        .plushCard()
                    }
                    .frame(maxWidth: 740, alignment: .leading)
                    .frame(maxWidth: .infinity)
                    .padding(.horizontal, 28)
                    .padding(.bottom, 26)
                }
            }
        }
    }
}

// MARK: - Tab 5: Estimator & Ledger

struct EstimatorTabView: View {
    @ObservedObject var store: CommsStore

    var apiAgents: [AgentItem] {
        (store.snapshot?.agents ?? []).filter { $0.transport == "openai_api" }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                Text("预估与账本")
                    .font(.system(.title2, weight: .bold))
                    .foregroundStyle(Theme.textPrimary)

                VStack(alignment: .leading, spacing: 12) {
                    Text("事前费用预估器").font(.system(.headline, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                    HStack(spacing: 12) {
                        Picker("模型", selection: $store.estAgentId) {
                            ForEach(apiAgents) { a in Text(a.display_name).tag(a.id) }
                        }.frame(width: 200)
                        TextField("字数", text: $store.estCharsText).textFieldStyle(.roundedBorder).frame(width: 82)
                        TextField("轮次", text: $store.estRoundsText).textFieldStyle(.roundedBorder).frame(width: 48)
                        Button { store.runEstimate() } label: {
                            Text("计算").font(.system(.callout, weight: .semibold)).foregroundStyle(.white)
                                .padding(.horizontal, 14).padding(.vertical, 6).background(Theme.accent).clipShape(Capsule())
                        }.buttonStyle(.plain)
                    }
                    if let est = store.estResult {
                        Divider().opacity(0.45)
                        HStack(spacing: 24) {
                            VStack(alignment: .leading) {
                                Text("单轮输入").font(.caption2).foregroundStyle(Theme.textSecondary)
                                Text("\(est.est_prompt_tokens) tok").font(.headline.monospacedDigit()).foregroundStyle(Theme.textPrimary)
                            }
                            VStack(alignment: .leading) {
                                Text("单轮常见").font(.caption2).foregroundStyle(Theme.textSecondary)
                                Text(String(format: "¥%.4f", est.single_typical_cny)).font(.headline.monospacedDigit()).foregroundStyle(Theme.positive)
                            }
                            VStack(alignment: .leading) {
                                Text("单轮最坏").font(.caption2).foregroundStyle(Theme.textSecondary)
                                Text(String(format: "¥%.4f", est.single_worst_cny)).font(.headline.monospacedDigit()).foregroundStyle(Theme.warning)
                            }
                            VStack(alignment: .leading) {
                                Text("\(est.rounds) 轮最坏总计").font(.caption2).foregroundStyle(Theme.textSecondary)
                                Text(String(format: "¥%.4f", est.total_worst_cny)).font(.headline.monospacedDigit()).foregroundStyle(Theme.danger)
                            }
                        }
                    }
                }
                .plushCard()

                VStack(alignment: .leading, spacing: 10) {
                    Text("最近调用账本").font(.system(.headline, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                    if let records = store.snapshot?.usage.recent, !records.isEmpty {
                        ForEach(records) { r in
                            HStack {
                                Text(String(r.created_at.suffix(8))).font(.caption.monospacedDigit()).foregroundStyle(Theme.textSecondary).frame(width: 64, alignment: .leading)
                                Text(r.agent_id).font(.caption.bold()).foregroundStyle(Theme.textPrimary).frame(width: 115, alignment: .leading)
                                Text(r.stage.isEmpty ? "-" : r.stage).font(.caption).foregroundStyle(Theme.textSecondary).lineLimit(1)
                                Spacer()
                                Text(String(format: "¥%.4f", r.actual_cost_cny)).font(.caption.monospacedDigit().bold()).foregroundStyle(Theme.textPrimary)
                                Text(r.status).font(.caption2).foregroundStyle(r.status == "ok" ? Theme.positive : Theme.danger)
                            }
                            .padding(.vertical, 2)
                        }
                    } else {
                        Text("暂无纯 API 调用记录。").font(.callout).foregroundStyle(Theme.textSecondary).padding(.vertical, 8)
                    }
                }
                .plushCard()
            }
            .frame(maxWidth: 740, alignment: .leading)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 28)
            .padding(.vertical, 26)
        }
    }
}

// MARK: - Tab 4.5: iMessage Steward (Dedicated AI Chat + Proxy Forwarding + Multimedia)

struct StewardTabView: View {
    @ObservedObject var store: CommsStore
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @FocusState private var isComposerFocused: Bool

    var apiAgents: [AgentItem] {
        (store.snapshot?.agents ?? []).filter { $0.transport == "openai_api" }
    }

    var chats: [StewardChatItem] {
        store.snapshot?.steward?.chats ?? []
    }

    var openForwards: [StewardForwardItem] {
        (store.snapshot?.steward?.forwards ?? []).filter { $0.status == "open" }
    }

    private func actionBadge(_ action: String) -> (label: String, color: Color)? {
        switch action {
        case "route_to_agent": return ("已转交节点", Theme.accent)
        case "approve_task":   return ("已批准任务", Theme.positive)
        case "reject_task":    return ("已驳回任务", Theme.danger)
        case "ask_clarify":    return ("待确认", Theme.warning)
        case "send_imessage":  return ("已发 iMessage", Theme.positive)
        case "proxy_forward":  return ("代理转发", Theme.warning)
        case "direct_reply":   return ("直接回复", Theme.textSecondary)
        default:               return nil
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            // Header
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 8) {
                        Text("助手")
                            .font(.system(.title2, weight: .bold))
                            .foregroundStyle(Theme.textPrimary)
                        Text(store.stewardEnabled ? "运行中" : "已停用")
                            .font(.system(.subheadline, weight: .semibold))
                            .foregroundStyle(store.stewardEnabled ? Theme.positive : Theme.textSecondary)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 2.5)
                            .background((store.stewardEnabled ? Theme.positive : Theme.textSecondary).opacity(0.14))
                            .clipShape(Capsule())
                    }
                    Text("当前模型：\(store.displayName(for: store.stewardModelId)) · 代理转发 + 兜底回复 + 多媒体")
                        .font(.callout)
                        .foregroundStyle(Theme.textSecondary)
                }
                Spacer()

                let memCount = (store.snapshot?.steward?.memories?.count ?? 0) + (store.snapshot?.steward?.group_memories?.count ?? 0)
                Button {
                    withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.18)) {
                        store.stewardShowMemories.toggle()
                    }
                } label: {
                    Label("长期记忆 (\(memCount))", systemImage: "brain.head.profile")
                        .font(.system(.callout, weight: .semibold))
                        .foregroundStyle(store.stewardShowMemories ? .white : Theme.accent)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(store.stewardShowMemories ? Theme.accent : Theme.accent.opacity(0.12))
                        .clipShape(Capsule())
                }
                .buttonStyle(.plain)

                Button {
                    withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.18)) {
                        store.stewardShowConfig.toggle()
                    }
                } label: {
                    Label(store.stewardShowConfig ? "收起设置" : "模型与人设", systemImage: "slider.horizontal.3")
                        .font(.system(.callout, weight: .semibold))
                        .foregroundStyle(store.stewardShowConfig ? .white : Theme.accent)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(store.stewardShowConfig ? Theme.accent : Theme.accent.opacity(0.12))
                        .clipShape(Capsule())
                }
                .buttonStyle(.plain)

                Button {
                    store.clearStewardChats(mode: "reset_context")
                } label: {
                    Image(systemName: "arrow.counterclockwise")
                        .font(.system(.callout, weight: .medium))
                        .foregroundStyle(Theme.textSecondary)
                        .frame(width: 28, height: 28)
                        .background(Theme.cardBg)
                        .clipShape(Circle())
                        .overlay(Circle().strokeBorder(Theme.hairline, lineWidth: 0.75))
                }
                .buttonStyle(.plain)
                .help("重置对话上下文，开启新话题")
                .accessibilityLabel("重置对话上下文")

                Button {
                    store.stewardShowClearConfirm = true
                } label: {
                    Image(systemName: "trash")
                        .font(.system(.callout, weight: .medium))
                        .foregroundStyle(chats.isEmpty ? Theme.textSecondary.opacity(0.45) : Theme.danger)
                        .frame(width: 28, height: 28)
                        .background(Theme.cardBg)
                        .clipShape(Circle())
                        .overlay(Circle().strokeBorder(Theme.hairline, lineWidth: 0.75))
                }
                .buttonStyle(.plain)
                .disabled(chats.isEmpty)
                .help("清空全部聊天记录")
                .accessibilityLabel("清空全部聊天记录")
                .confirmationDialog("确定要清空 助手的全部聊天记录吗？", isPresented: $store.stewardShowClearConfirm, titleVisibility: .visible) {
                    Button("确认清空", role: .destructive) {
                        store.clearStewardChats(mode: "all")
                    }
                    Button("取消", role: .cancel) {}
                }
            }
            .frame(maxWidth: 740)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, 28)
            .padding(.top, 22)
            .padding(.bottom, 12)

            // Collapsible Config Card
            if store.stewardShowConfig {
                VStack(alignment: .leading, spacing: 12) {
                    HStack(spacing: 14) {
                        Toggle("启用管家", isOn: $store.stewardEnabled)
                            .toggleStyle(.switch)
                            .controlSize(.small)
                            .font(.system(.callout, weight: .medium))
                        Spacer()
                        Picker("管家模型", selection: $store.stewardModelId) {
                            ForEach(apiAgents) { a in
                                Text(a.display_name).tag(a.id)
                            }
                        }
                        .frame(width: 240)
                    }

                    HStack(spacing: 16) {
                        Toggle("代理转发其他 AI 消息", isOn: $store.stewardProxyForward)
                            .toggleStyle(.switch)
                            .controlSize(.small)
                            .font(.callout)
                        Toggle("兜底回复 iMessage", isOn: $store.stewardAutoReply)
                            .toggleStyle(.switch)
                            .controlSize(.small)
                            .font(.callout)
                        Toggle("App 发言同步到 iMessage", isOn: $store.stewardSyncToIMessage)
                            .toggleStyle(.switch)
                            .controlSize(.small)
                            .font(.callout)
                    }

                    VStack(alignment: .leading, spacing: 5) {
                        HStack(spacing: 6) {
                            Text("主人模式 · 私聊人设")
                                .font(.system(.subheadline, weight: .semibold))
                                .foregroundStyle(Theme.textPrimary)
                            Text("完整权限（改代码 / 操作桌面 / 查文件 / 记忆 / 联网）")
                                .font(.caption)
                                .foregroundStyle(Theme.textSecondary)
                        }
                        TextField("输入主人私聊人设提示词...", text: $store.stewardPrompt, axis: .vertical)
                            .textFieldStyle(.roundedBorder)
                            .font(.callout)
                            .lineLimit(3...5)
                    }

                    VStack(alignment: .leading, spacing: 5) {
                        HStack(spacing: 6) {
                            Text("群聊模式 · 群聊人设")
                                .font(.system(.subheadline, weight: .semibold))
                                .foregroundStyle(Theme.textPrimary)
                            Text("独立人设（拦截改代码 / 操作桌面 / 读本地文件）")
                                .font(.caption)
                                .foregroundStyle(Theme.textSecondary)
                        }
                        TextField("输入群聊模式人设提示词...", text: $store.stewardGroupPrompt, axis: .vertical)
                            .textFieldStyle(.roundedBorder)
                            .font(.callout)
                            .lineLimit(3...5)
                    }

                    HStack {
                        Spacer()
                        Button {
                            store.saveStewardConfig()
                        } label: {
                            Text("保存管家配置")
                                .font(.system(.callout, weight: .semibold))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 16)
                                .padding(.vertical, 6)
                                .background(Theme.accent)
                                .clipShape(Capsule())
                        }
                        .buttonStyle(.plain)
                    }
                }
                .plushCard(cornerRadius: 18, padding: 15)
                .frame(maxWidth: 740)
                .padding(.horizontal, 28)
                .padding(.bottom, 10)
            }

            // Collapsible Long-Term Memories Card (Owner vs Group strictly separated)
            if store.stewardShowMemories {
                let isGroupMem = (store.stewardMemoryScope == "group")
                let ownerCount = store.snapshot?.steward?.memories?.count ?? 0
                let groupCount = store.snapshot?.steward?.group_memories?.count ?? 0
                let memories = isGroupMem ? (store.snapshot?.steward?.group_memories ?? []) : (store.snapshot?.steward?.memories ?? [])
                VStack(alignment: .leading, spacing: 10) {
                    HStack(spacing: 12) {
                        Label(isGroupMem ? "群聊助手记忆（\(groupCount)）" : "工作助手记忆（\(ownerCount)）", systemImage: "brain.head.profile")
                            .font(.system(.body, weight: .semibold))
                            .foregroundStyle(Theme.textPrimary)
                        Picker("", selection: $store.stewardMemoryScope) {
                            Text("工作助手 (\(ownerCount))").tag("owner")
                            Text("群聊助手 (\(groupCount))").tag("group")
                        }
                        .labelsHidden()
                        .pickerStyle(.segmented)
                        .frame(width: 210)
                        Spacer()
                        Toggle("自动提取记忆", isOn: $store.stewardAutoMemory)
                            .toggleStyle(.switch)
                            .controlSize(.small)
                            .font(.callout)
                            .onChange(of: store.stewardAutoMemory) { _ in
                                store.saveStewardConfig()
                            }
                        if !memories.isEmpty {
                            Button("清空当前") {
                                store.clearAllStewardMemories()
                            }
                            .font(.system(.subheadline, weight: .medium))
                            .foregroundStyle(Theme.danger)
                            .buttonStyle(.plain)
                        }
                    }

                    HStack(spacing: 8) {
                        Picker("", selection: $store.stewardNewMemoryCategory) {
                            Text("偏好").tag("preference")
                            Text("规则").tag("rule")
                            Text("事实").tag("fact")
                        }
                        .labelsHidden()
                        .frame(width: 78)

                        TextField("手动添加长期记忆（如：以后周报只发核心结论）", text: $store.stewardNewMemoryText)
                            .textFieldStyle(.roundedBorder)
                            .font(.callout)
                            .onSubmit {
                                store.saveStewardMemory()
                            }

                        Button {
                            store.saveStewardMemory()
                        } label: {
                            Text("记住")
                                .font(.system(.callout, weight: .semibold))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 5)
                                .background(Theme.accent)
                                .clipShape(Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(store.stewardNewMemoryText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }

                    if memories.isEmpty {
                        Text("暂无长期记忆。在对话中说「记住…」「以后都…」会自动保存，也可上方手动添加。")
                            .font(.subheadline)
                            .foregroundStyle(Theme.textSecondary)
                            .padding(.vertical, 4)
                    } else {
                        ScrollView {
                            VStack(spacing: 6) {
                                ForEach(memories) { mem in
                                    HStack(alignment: .center, spacing: 8) {
                                        let catText = mem.category == "rule" ? "规则" : (mem.category == "fact" ? "事实" : "偏好")
                                        Text(catText)
                                            .font(.system(.caption, weight: .semibold))
                                            .foregroundStyle(Theme.accent)
                                            .padding(.horizontal, 7)
                                            .padding(.vertical, 2)
                                            .background(Theme.accent.opacity(0.12))
                                            .clipShape(Capsule())

                                        Text(mem.content)
                                            .font(.callout)
                                            .foregroundStyle(Theme.textPrimary)
                                            .frame(maxWidth: .infinity, alignment: .leading)

                                        Button {
                                            store.deleteStewardMemory(mem.id)
                                        } label: {
                                            Image(systemName: "xmark.circle.fill")
                                                .font(.body)
                                                .foregroundStyle(Theme.textSecondary.opacity(0.7))
                                        }
                                        .buttonStyle(.plain)
                                    }
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 6)
                                    .background(Theme.cardBg.opacity(0.6))
                                    .clipShape(RoundedRectangle(cornerRadius: 10))
                                }
                            }
                        }
                        .frame(maxHeight: 165)
                    }
                }
                .plushCard(cornerRadius: 18, padding: 15)
                .frame(maxWidth: 740)
                .padding(.horizontal, 28)
                .padding(.bottom, 10)
            }

            // Open Forwards Strip
            if !openForwards.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        Label("待你回复的转发 (\(openForwards.count))", systemImage: "bell.badge.fill")
                            .font(.system(.subheadline, weight: .semibold))
                            .foregroundStyle(Theme.warning)
                        ForEach(openForwards.prefix(5)) { fw in
                            Text(fw.title.isEmpty ? fw.source : fw.title)
                                .font(.subheadline)
                                .foregroundStyle(Theme.textPrimary)
                                .lineLimit(1)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 4)
                                .background(Theme.warning.opacity(0.14))
                                .clipShape(Capsule())
                        }
                    }
                    .padding(.horizontal, 28)
                }
                .frame(maxWidth: 796)
                .padding(.bottom, 8)
            }

            // Chat Stream
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(spacing: 12) {
                        if chats.isEmpty && store.stewardAwaitingReplyUntil == nil {
                            VStack(spacing: 8) {
                                Image(systemName: "message.badge.waveform")
                                    .font(.largeTitle)
                                    .foregroundStyle(Theme.textSecondary)
                                Text("还没有对话记录")
                                    .font(.system(.headline, weight: .medium))
                                    .foregroundStyle(Theme.textPrimary)
                                Text("你可以在这里直接和 助手对话、发图片，或者回复它代理转发过来的 AI 汇报。")
                                    .font(.callout)
                                    .foregroundStyle(Theme.textSecondary)
                                    .multilineTextAlignment(.center)
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 52)
                            .plushCard()
                        } else {
                            ForEach(chats) { item in
                                StewardChatBubble(item: item, actionBadge: actionBadge(item.action_type))
                                    .id(item.id)
                            }
                        }

                        if store.stewardAwaitingReplyUntil != nil {
                            HStack(spacing: 10) {
                                ProgressView().controlSize(.small)
                                Text("助手正在思考并分流处理...")
                                    .font(.system(.callout, weight: .medium))
                                    .foregroundStyle(Theme.textSecondary)
                                Spacer()
                                Button("取消等待") {
                                    store.stopStewardFastPoll()
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.mini)
                            }
                            .plushCard(cornerRadius: 16, padding: 12)
                            .id("steward_thinking")
                        }
                    }
                    .frame(maxWidth: 740)
                    .frame(maxWidth: .infinity)
                    .padding(.horizontal, 28)
                    .padding(.vertical, 10)
                }
                .onChange(of: chats.count) { _ in
                    if let last = chats.last {
                        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.2)) {
                            proxy.scrollTo(last.id, anchor: .bottom)
                        }
                    }
                }
                .onChange(of: store.stewardAwaitingReplyUntil) { until in
                    if until != nil {
                        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.2)) {
                            proxy.scrollTo("steward_thinking", anchor: .bottom)
                        }
                    }
                }
            }

            // Bottom Multimedia Composer
            VStack(alignment: .leading, spacing: 8) {
                if !store.stewardPendingMediaPaths.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(store.stewardPendingMediaPaths, id: \.self) { path in
                                ZStack(alignment: .topTrailing) {
                                    if let img = NSImage(contentsOfFile: path) {
                                        Image(nsImage: img)
                                            .resizable()
                                            .aspectRatio(contentMode: .fill)
                                            .frame(width: 56, height: 56)
                                            .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                                    } else {
                                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                                            .fill(Theme.cardElevated)
                                            .frame(width: 56, height: 56)
                                            .overlay(Image(systemName: "photo").foregroundStyle(Theme.textSecondary))
                                    }
                                    Button {
                                        store.removeStewardMediaPath(path)
                                    } label: {
                                        Image(systemName: "xmark.circle.fill")
                                            .font(.headline)
                                            .foregroundStyle(.white)
                                            .background(Color.black.opacity(0.6).clipShape(Circle()))
                                    }
                                    .buttonStyle(.plain)
                                    .offset(x: 4, y: -4)
                                }
                            }
                        }
                        .padding(.top, 4)
                    }
                }

                HStack(spacing: 10) {
                    Button {
                        store.pickStewardMediaFiles()
                    } label: {
                        Image(systemName: "photo.on.rectangle.angled")
                            .font(.system(.headline, weight: .medium))
                            .foregroundStyle(Theme.accent)
                            .frame(width: 30, height: 30)
                            .background(Theme.accent.opacity(0.10))
                            .clipShape(Circle())
                    }
                    .buttonStyle(.plain)
                    .help("选择本地图片发送给管家或经由 iMessage 发出")
                    .accessibilityLabel("选择本地图片")

                    TextField("输入消息，或直接回复上方转发内容（支持回车发送）...", text: $store.stewardInputText)
                        .textFieldStyle(.plain)
                        .font(.body)
                        .foregroundStyle(Theme.textPrimary)
                        .focused($isComposerFocused)
                        .disabled(store.stewardIsSending)
                        .onSubmit { store.sendStewardMessage() }

                    let canSend = !store.stewardIsSending && (!store.stewardInputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !store.stewardPendingMediaPaths.isEmpty)
                    Button {
                        store.sendStewardMessage()
                    } label: {
                        Image(systemName: "arrow.up")
                            .font(.system(.body, weight: .bold))
                            .foregroundStyle(.white)
                            .frame(width: 30, height: 30)
                            .background(canSend ? Theme.accent : Theme.textSecondary.opacity(0.35))
                            .clipShape(Circle())
                    }
                    .buttonStyle(.plain)
                    .disabled(!canSend)
                    .help("发送消息")
                    .accessibilityLabel("发送消息")
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .background(Theme.cardBg)
            .clipShape(RoundedRectangle(cornerRadius: 22, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 1))
            .frame(maxWidth: 740)
            .padding(.horizontal, 28)
            .padding(.bottom, 20)
            .padding(.top, 6)
        }
    }
}

struct StewardChatBubble: View {
    let item: StewardChatItem
    let actionBadge: (label: String, color: Color)?

    var isUser: Bool { item.role == "user" }
    var isForward: Bool { item.role == "forward" }

    var body: some View {
        HStack {
            if isUser { Spacer(minLength: 80) }

            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 6) {
                    Text(isUser ? "我" : (isForward ? "代理转发" : "助手"))
                        .font(.system(.subheadline, weight: .semibold))
                        .foregroundStyle(isUser ? Theme.accent : (isForward ? Theme.warning : Theme.positive))

                    Text(item.channel)
                        .font(.caption)
                        .foregroundStyle(Theme.textSecondary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 1.5)
                        .background(Theme.cardElevated)
                        .clipShape(Capsule())

                    if let badge = actionBadge, !isUser {
                        Text(badge.label)
                            .font(.system(.caption, weight: .semibold))
                            .foregroundStyle(badge.color)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 1.5)
                            .background(badge.color.opacity(0.14))
                            .clipShape(Capsule())
                    }

                    Spacer(minLength: 10)

                    Text(String(item.created_at.suffix(8)))
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(Theme.textSecondary)
                }

                if !item.text.isEmpty {
                    MarkdownText(text: item.text, fontSize: 13, color: Theme.textPrimary)
                }

                if !item.media_paths.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(item.media_paths, id: \.self) { path in
                                Button {
                                    NSWorkspace.shared.open(URL(fileURLWithPath: path))
                                } label: {
                                    if let nsImg = NSImage(contentsOfFile: path) {
                                        Image(nsImage: nsImg)
                                            .resizable()
                                            .aspectRatio(contentMode: .fill)
                                            .frame(width: 150, height: 110)
                                            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                                            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.75))
                                    } else {
                                        HStack(spacing: 5) {
                                            Image(systemName: "paperclip")
                                            Text(URL(fileURLWithPath: path).lastPathComponent)
                                                .lineLimit(1)
                                        }
                                        .font(.subheadline)
                                        .foregroundStyle(Theme.accent)
                                        .padding(.horizontal, 10)
                                        .padding(.vertical, 6)
                                        .background(Theme.cardElevated)
                                        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                                    }
                                }
                                .buttonStyle(.plain)
                                .help("点击打开：\(path)")
                            }
                        }
                    }
                }

                if !item.action_detail.isEmpty {
                    Text(item.action_detail)
                        .font(.subheadline)
                        .foregroundStyle(Theme.textSecondary)
                }
            }
            .padding(13)
            .background(isUser ? Theme.accent.opacity(0.10) : (isForward ? Theme.warning.opacity(0.08) : Theme.cardBg))
            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .strokeBorder(isUser ? Theme.accent.opacity(0.25) : (isForward ? Theme.warning.opacity(0.28) : Theme.hairline), lineWidth: 0.75)
            )
            .frame(maxWidth: 560, alignment: .leading)

            if !isUser { Spacer(minLength: 80) }
        }
    }
}

// MARK: - AppDelegate (Portable + Standalone + Close-to-MenuBar Popover)

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, UNUserNotificationCenterDelegate {
    static weak var shared: AppDelegate?

    var statusItem: NSStatusItem?
    var popover: NSPopover?
    var mainWindow: NSWindow?
    var serverProcess: Process?
    private var iconBreathTimer: Timer?
    private var menuBarFrames: [NSImage] = []
    private var dockFrames: [NSImage] = []
    private var breathTick: Int = 0

    func applicationDidFinishLaunching(_ notification: Notification) {
        AppDelegate.shared = self
        NSApp.appearance = CommsStore.shared.appearance.nsAppearance
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        center.requestAuthorization(options: [.alert, .sound, .badge]) { _, _ in }
        setupMainMenu()
        startBackendServerIfNeeded()
        setupStatusItemAndPopover()
        startBreathingIcons()
        showMainWindow()
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter,
                                willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .sound])
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter,
                                didReceive response: UNNotificationResponse,
                                withCompletionHandler completionHandler: @escaping () -> Void) {
        let tab = response.notification.request.content.userInfo["tab"] as? String
        DispatchQueue.main.async {
            if tab == "tasks" {
                CommsStore.shared.selectedTab = .tasks
                CommsStore.shared.refreshTasks()
            } else if tab == "notify" {
                CommsStore.shared.selectedTab = .notify
                CommsStore.shared.notifySubTab = "timeline"
            }
            self.showMainWindow()
            completionHandler()
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        iconBreathTimer?.invalidate()
        iconBreathTimer = nil
        if let proc = serverProcess, proc.isRunning { proc.terminate() }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showMainWindow()
        return true
    }

    func applyAppearance(_ mode: AppearanceMode) {
        mainWindow?.appearance = mode.nsAppearance
        popover?.appearance = mode.nsAppearance
    }

    private func resolveBackendScript() -> String? {
        let fm = FileManager.default
        let appDir = Bundle.main.bundleURL.deletingLastPathComponent()
        let sibling = appDir.appendingPathComponent("comms_api_server.py").path
        if fm.fileExists(atPath: sibling) {
            UserDefaults.standard.set(appDir.path, forKey: "aicomms_last_root_dir")
            return sibling
        }
        if let saved = UserDefaults.standard.string(forKey: "aicomms_last_root_dir") {
            let c = URL(fileURLWithPath: saved).appendingPathComponent("comms_api_server.py").path
            if fm.fileExists(atPath: c) { return c }
        }
        let cwd = URL(fileURLWithPath: fm.currentDirectoryPath).appendingPathComponent("comms_api_server.py").path
        return fm.fileExists(atPath: cwd) ? cwd : nil
    }

    private func checkBackendHealth(port: Int) -> (alive: Bool, hasNotifyClear: Bool) {
        let sem = DispatchSemaphore(value: 0)
        var alive = false
        var hasCapabilities = false
        if let url = URL(string: "http" + "://127.0.0.1:\(port)/api/health") {
            var req = URLRequest(url: url)
            req.timeoutInterval = 0.8
            URLSession.shared.dataTask(with: req) { data, resp, _ in
                if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                    alive = true
                    if let data = data,
                       let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                       let nc = obj["notify_clear"] as? Bool, nc,
                       let sched = obj["schedules"] as? Bool, sched,
                       let stw = obj["steward"] as? Bool, stw {
                        hasCapabilities = true
                    }
                }
                sem.signal()
            }.resume()
            _ = sem.wait(timeout: .now() + 1.0)
        }
        return (alive, hasCapabilities)
    }

    private func startBackendServerIfNeeded() {
        let h8722 = checkBackendHealth(port: 8722)
        if h8722.alive && h8722.hasNotifyClear {
            CommsStore.shared.baseEndpoint = "http" + "://127.0.0.1:8722"
            return
        }

        let targetPort = h8722.alive ? 8723 : 8722
        if targetPort == 8723 {
            let h8723 = checkBackendHealth(port: 8723)
            if h8723.alive && h8723.hasNotifyClear {
                CommsStore.shared.baseEndpoint = "http" + "://127.0.0.1:8723"
                return
            }
        }

        CommsStore.shared.baseEndpoint = "http" + "://127.0.0.1:\(targetPort)"
        guard let script = resolveBackendScript() else { return }

        let scriptDir = URL(fileURLWithPath: script).deletingLastPathComponent()
        let venvPy = scriptDir.appendingPathComponent(".venv/bin/python").path
        let brewPy = "/opt/homebrew/bin/python3.12"
        let fm = FileManager.default
        let pyPath = fm.isExecutableFile(atPath: venvPy) ? venvPy : (fm.isExecutableFile(atPath: brewPy) ? brewPy : "/usr/bin/python3")
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pyPath)
        proc.arguments = [script, "--port", String(targetPort)]
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        try? proc.run()
        serverProcess = proc
        Thread.sleep(forTimeInterval: 0.45)
    }

    private func setupStatusItemAndPopover() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let btn = item.button {
            btn.image = makeSchemeCMenuBarIcon(breath: 0.0)
            btn.imagePosition = .imageLeading
            btn.title = ""
            btn.action = #selector(togglePopover(_:))
            btn.target = self
        }
        statusItem = item

        let pop = NSPopover()
        pop.behavior = .transient
        pop.animates = true
        pop.appearance = CommsStore.shared.appearance.nsAppearance
        pop.contentViewController = NSHostingController(rootView: MenuBarPopoverView())
        popover = pop
    }

    private func startBreathingIcons() {
        let halfSteps = 36
        menuBarFrames = (0..<halfSteps).map { i in
            let s = 0.5 - 0.5 * cos(.pi * Double(i) / Double(halfSteps - 1))
            let eased = s * s * (3.0 - 2.0 * s)
            return makeSchemeCMenuBarIcon(breath: CGFloat(eased))
        }
        dockFrames = (0..<halfSteps).map { i in
            let s = 0.5 - 0.5 * cos(.pi * Double(i) / Double(halfSteps - 1))
            let eased = s * s * (3.0 - 2.0 * s)
            return makeSchemeCDockIcon(breath: CGFloat(eased))
        }
        let cycleLen = (halfSteps - 1) * 2
        let timer = Timer(timeInterval: 0.05, repeats: true) { [weak self] _ in
            guard let self = self, !self.menuBarFrames.isEmpty else { return }
            self.breathTick = (self.breathTick + 1) % cycleLen
            let idx = self.breathTick < halfSteps ? self.breathTick : (cycleLen - self.breathTick)
            if let btn = self.statusItem?.button {
                btn.image = self.menuBarFrames[idx]
            }
            if NSApp.activationPolicy() == .regular, idx < self.dockFrames.count {
                NSApp.applicationIconImage = self.dockFrames[idx]
            }
        }
        timer.tolerance = 0.015
        RunLoop.main.add(timer, forMode: .common)
        iconBreathTimer = timer
    }

    func updateStatusBarTitle(with snap: StateSnapshot) {
        if let btn = statusItem?.button {
            let daily = snap.usage.global_daily_cost_cny
            let monthly = snap.usage.global_monthly_cost_cny
            let limit = snap.global_budget.daily_limit_cny
            let pending = snap.notify.pending_count
            let costStr = daily >= 10.0 ? String(format: "¥%.1f", daily) : String(format: "¥%.2f", daily)
            let titleText = pending > 0 ? " \(costStr) · \(pending)" : " \(costStr)"
            btn.font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium)
            btn.title = titleText
            btn.toolTip = String(format: "AIComms 今日 ¥%.3f / 上限 ¥%.0f · 本月 ¥%.2f", daily, limit, monthly)
        }
    }

    @objc func togglePopover(_ sender: AnyObject?) {
        guard let pop = popover, let btn = statusItem?.button else { return }
        if pop.isShown {
            pop.performClose(sender)
        } else {
            CommsStore.shared.refresh()
            pop.appearance = CommsStore.shared.appearance.nsAppearance
            pop.show(relativeTo: btn.bounds, of: btn, preferredEdge: .minY)
            pop.contentViewController?.view.window?.makeKey()
        }
    }

    func closePopoverAndOpenMain() {
        popover?.performClose(nil)
        showMainWindow()
    }

    func closePopoverAndOpenNotify() {
        CommsStore.shared.selectedTab = .notify
        CommsStore.shared.notifySubTab = "timeline"
        popover?.performClose(nil)
        showMainWindow()
    }

    @objc func quitApp() { NSApp.terminate(nil) }

    private func setupMainMenu() {
        let mainMenu = NSMenu()

        // App Menu
        let appMenuItem = NSMenuItem()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "打开主窗口", action: #selector(openMainFromMenu), keyEquivalent: "0")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "隐藏 AIComms", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let hideOthers = appMenu.addItem(withTitle: "隐藏其他", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(withTitle: "显示全部", action: #selector(NSApplication.unhideAllApplications(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "退出 AIComms", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appMenuItem.submenu = appMenu
        mainMenu.addItem(appMenuItem)

        // Edit Menu (enables native Cmd+C/V/X/A/Z in all TextFields)
        let editMenuItem = NSMenuItem()
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        let redo = editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu
        mainMenu.addItem(editMenuItem)

        // View Menu (Cmd+R refresh, Cmd+1..7 tab shortcuts)
        let viewMenuItem = NSMenuItem()
        let viewMenu = NSMenu(title: "显示")
        viewMenu.addItem(withTitle: "刷新当前数据", action: #selector(refreshFromMenu), keyEquivalent: "r")
        viewMenu.addItem(.separator())
        for (idx, tab) in SidebarTab.allCases.enumerated() {
            let item = viewMenu.addItem(withTitle: tab.rawValue, action: #selector(selectTabFromMenu(_:)), keyEquivalent: "\(idx + 1)")
            item.tag = idx
        }
        viewMenuItem.submenu = viewMenu
        mainMenu.addItem(viewMenuItem)

        // Window Menu
        let windowMenuItem = NSMenuItem()
        let windowMenu = NSMenu(title: "窗口")
        windowMenu.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        windowMenu.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenuItem.submenu = windowMenu
        mainMenu.addItem(windowMenuItem)
        NSApp.windowsMenu = windowMenu

        NSApp.mainMenu = mainMenu
    }

    @objc private func openMainFromMenu() {
        showMainWindow()
    }

    @objc private func refreshFromMenu() {
        CommsStore.shared.refresh()
        if CommsStore.shared.selectedTab == .tasks {
            CommsStore.shared.refreshTasks()
        }
        CommsStore.shared.showToast("已刷新")
    }

    @objc private func selectTabFromMenu(_ sender: NSMenuItem) {
        let tabs = SidebarTab.allCases
        guard sender.tag >= 0 && sender.tag < tabs.count else { return }
        CommsStore.shared.selectedTab = tabs[sender.tag]
        showMainWindow()
    }


    func showMainWindow() {
        NSApp.setActivationPolicy(.regular)
        if mainWindow == nil {
            let hosting = NSHostingController(rootView: MainDashboardView())
            let win = NSWindow(contentViewController: hosting)
            win.title = "AIComms"
            win.setContentSize(NSSize(width: 1020, height: 690))
            win.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
            win.titleVisibility = .hidden
            win.titlebarAppearsTransparent = true
            win.appearance = CommsStore.shared.appearance.nsAppearance
            win.center()
            win.delegate = self
            win.isReleasedWhenClosed = false
            mainWindow = win
        }
        mainWindow?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.orderOut(nil)
        NSApp.setActivationPolicy(.accessory)
        return false
    }
}

// MARK: - Entry

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
