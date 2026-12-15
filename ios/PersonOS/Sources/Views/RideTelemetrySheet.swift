import Charts
import CoreLocation
import MapKit
import SwiftUI

// MARK: - WGS-84 -> GCJ-02 Transform for Apple Maps in Mainland China

enum ChinaCoordTransform {
    private static let a = 6378245.0, ee = 0.00669342162296594323

    static func toMapKitCoordinate(lat: Double, lng: Double) -> CLLocationCoordinate2D {
        if lng < 72.004 || lng > 137.8347 || lat < 0.8293 || lat > 55.8271 {
            return CLLocationCoordinate2D(latitude: lat, longitude: lng)
        }
        var dLat = transformLat(lng - 105.0, lat - 35.0)
        var dLng = transformLng(lng - 105.0, lat - 35.0)
        let radLat = lat / 180.0 * .pi
        var magic = sin(radLat); magic = 1.0 - ee * magic * magic
        let sqrtMagic = sqrt(magic)
        dLat = (dLat * 180.0) / ((a * (1.0 - ee)) / (magic * sqrtMagic) * .pi)
        dLng = (dLng * 180.0) / (a / sqrtMagic * cos(radLat) * .pi)
        return CLLocationCoordinate2D(latitude: lat + dLat, longitude: lng + dLng)
    }

    private static func transformLat(_ x: Double, _ y: Double) -> Double {
        var r = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * sqrt(abs(x))
        r += (20.0 * sin(6.0 * x * .pi) + 20.0 * sin(2.0 * x * .pi)) * 2.0 / 3.0
        r += (20.0 * sin(y * .pi) + 40.0 * sin(y / 3.0 * .pi)) * 2.0 / 3.0
        return r + (160.0 * sin(y / 12.0 * .pi) + 320.0 * sin(y * .pi / 30.0)) * 2.0 / 3.0
    }

    private static func transformLng(_ x: Double, _ y: Double) -> Double {
        var r = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * sqrt(abs(x))
        r += (20.0 * sin(6.0 * x * .pi) + 20.0 * sin(2.0 * x * .pi)) * 2.0 / 3.0
        r += (20.0 * sin(x * .pi) + 40.0 * sin(x / 3.0 * .pi)) * 2.0 / 3.0
        return r + (150.0 * sin(x / 12.0 * .pi) + 300.0 * sin(x / 30.0 * .pi)) * 2.0 / 3.0
    }
}

// MARK: - 1. Career Power Curve Card

struct CareerPowerCurveCard: View {
    let powerCurves: PowerCurvesPayload
    var wkgTarget: Double? = nil
    var onOpenRide: (RideSheetRequest) -> Void

    @State private var useWkg = false
    @State private var selectedLabel: String?

    private var plotAnchors: [PowerCurveAnchor] { powerCurves.anchors ?? [] }
    private var anchors: [PowerCurveAnchor] { plotAnchors.filter { $0.sec >= 60 } }
    private var activeAnchor: PowerCurveAnchor? {
        if let lbl = selectedLabel, let hit = plotAnchors.first(where: { $0.label == lbl }) { return hit }
        return anchors.first(where: { $0.sec == 1200 }) ?? anchors.first
    }

    var body: some View {
        VStack(alignment: .leading, spacing: POSSpace.m) {
            HStack(alignment: .center, spacing: POSSpace.s) {
                if let a = activeAnchor {
                    Text("\(a.cp_label) · 生涯 \(primaryText(a.all)) · 近 42 天 \(compactText(a.d42))")
                        .font(.subheadline.monospacedDigit().weight(.semibold))
                        .foregroundStyle(.primary).lineLimit(2).minimumScaleFactor(0.85)
                }
                Spacer(minLength: POSSpace.xs)
                Picker("单位", selection: $useWkg) { Text("W").tag(false); Text("W/kg").tag(true) }
                    .pickerStyle(.segmented).fixedSize()
                    .onChange(of: useWkg) { _, _ in POSHaptic.selection() }
            }

            if !plotAnchors.isEmpty { curveChart }

            LazyVGrid(columns: [GridItem(.flexible(), spacing: POSSpace.s), GridItem(.flexible(), spacing: POSSpace.s)], spacing: POSSpace.s) {
                ForEach(anchors) { a in anchorTile(a) }
            }
        }
    }

    private var curveChart: some View {
        let labels = plotAnchors.map(\.label)
        let preferred: Set<Int> = [5, 60, 300, 1200, 3600]
        let pTicks = plotAnchors.enumerated().compactMap { preferred.contains($0.element.sec) ? $0.offset : nil }
        let xTicks = pTicks.count >= 3 ? pTicks : ChartPalette.sparseIndices(count: plotAnchors.count, maxTicks: 5)
        let xDomain: ClosedRange<Double> = plotAnchors.count <= 1 ? -0.5...0.5 : 0.0...Double(plotAnchors.count - 1)
        let showTarget = useWkg ? wkgTarget : nil
        return VStack(alignment: .leading, spacing: POSSpace.m) {
            Chart {
                if let target = showTarget {
                    RuleMark(y: .value("目标", target))
                        .lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4])).foregroundStyle(Color.secondary.opacity(0.8))
                        .annotation(position: .top, alignment: .trailing) {
                            Text("目标 \(POSFormat.num(target, "W/kg", digits: 1))").font(.caption2).foregroundStyle(.secondary)
                        }
                }
                ForEach(Array(plotAnchors.enumerated()), id: \.offset) { idx, a in
                    let x = Double(idx)
                    if let v = valueOf(a.all) {
                        LineMark(x: .value("时长", x), y: .value("功率", v), series: .value("周期", "生涯"))
                            .foregroundStyle(.blue).lineStyle(StrokeStyle(lineWidth: 2.2)).interpolationMethod(.catmullRom)
                        PointMark(x: .value("时长", x), y: .value("功率", v))
                            .foregroundStyle(.blue).symbolSize(selectedLabel == a.label ? 60 : 18)
                    }
                    if let v = valueOf(a.oneYear) {
                        LineMark(x: .value("时长", x), y: .value("功率", v), series: .value("周期", "近1年"))
                            .foregroundStyle(.teal).lineStyle(StrokeStyle(lineWidth: 1.6, dash: [4, 3])).interpolationMethod(.catmullRom)
                    }
                    if let v = valueOf(a.d42) {
                        LineMark(x: .value("时长", x), y: .value("功率", v), series: .value("周期", "近42天"))
                            .foregroundStyle(.orange).lineStyle(StrokeStyle(lineWidth: 2)).interpolationMethod(.catmullRom)
                    }
                }
                if let selIdx = selectedLabel.flatMap({ labels.firstIndex(of: $0) }) {
                    RuleMark(x: .value("选中", Double(selIdx)))
                        .foregroundStyle(Color.secondary.opacity(0.6)).lineStyle(StrokeStyle(lineWidth: 1, dash: [3, 3]))
                }
            }
            .chartYScale(domain: .automatic(includesZero: false))
            .chartXScale(domain: xDomain)
            .chartXSelection(value: ChartPalette.indexSelection(labels: labels, selectedLabel: $selectedLabel))
            .onChange(of: selectedLabel) { _, val in if val != nil { POSHaptic.selection() } }
            .chartXAxis { ChartPalette.indexedXAxis(labels: labels, ticks: xTicks) }
            .frame(height: 180)
            .accessibilityLabel("生涯功率曲线")
            .accessibilityValue(anchors.map { "\($0.cp_label) \(primaryText($0.all))" }.joined(separator: "，"))

            VStack(alignment: .leading, spacing: POSSpace.xs) {
                HStack(spacing: POSSpace.m) {
                    LegendDot(color: .blue, text: "生涯最佳")
                    LegendDot(color: .teal, text: "近 1 年", dashed: true)
                    LegendDot(color: .orange, text: "近 42 天")
                    if showTarget != nil { LegendDot(color: .secondary, text: "目标", dashed: true) }
                }
                .font(.caption).foregroundStyle(.secondary)
                Text("CP = 对应时长内的个人最高平均功率").font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func anchorTile(_ a: PowerCurveAnchor) -> some View {
        let pctOfPR: Int? = {
            guard let aw = a.all?.watts, aw > 0, let dw = a.d42?.watts else { return nil }
            return Int((dw / aw * 100.0).rounded())
        }()
        return Button {
            if let aid = a.all?.activity_id, !aid.isEmpty {
                POSHaptic.light()
                onOpenRide(RideSheetRequest(activityId: aid, title: "\(a.cp_label) PR · \(a.all?.activity_name ?? "")"))
            }
        } label: {
            VStack(alignment: .leading, spacing: POSSpace.xs) {
                HStack {
                    Text(a.cp_label).font(.footnote.weight(.semibold)).foregroundStyle(.secondary)
                    Spacer()
                    if let pct = pctOfPR {
                        Text("近 42 天 \(pct)%").font(.caption.monospacedDigit().weight(.semibold))
                            .foregroundStyle(pct >= 96 ? POSTheme.goodText : .secondary)
                    }
                }
                HStack(alignment: .firstTextBaseline, spacing: POSSpace.xs) {
                    Text(primaryText(a.all)).font(.system(.title3, design: .rounded).monospacedDigit().weight(.bold))
                        .foregroundStyle(.primary).lineLimit(1).minimumScaleFactor(0.8)
                    Text(secondaryText(a.all)).font(.caption.monospacedDigit()).foregroundStyle(.secondary).lineLimit(1)
                }
                HStack {
                    Text("近 42 天 \(compactText(a.d42))").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                    Spacer()
                    if a.all?.activity_id != nil {
                        Image(systemName: "chevron.right").font(.caption.weight(.semibold)).foregroundStyle(.tertiary)
                    }
                }
            }
            .padding(POSSpace.m).frame(maxWidth: .infinity, alignment: .leading)
            .background(POSTheme.nestedSurface, in: RoundedRectangle(cornerRadius: POSRadius.control, style: .continuous))
            .accessibilityElement(children: .combine)
        }
        .buttonStyle(POSScaleButtonStyle())
    }

    private func valueOf(_ w: PowerCurveWindowValue?) -> Double? { useWkg ? w?.wkg : w?.watts }
    private func primaryText(_ w: PowerCurveWindowValue?) -> String {
        guard let w else { return "—" }
        return useWkg ? POSFormat.num(w.wkg, "W/kg", digits: 2) : POSFormat.num(w.watts, "W", digits: 0)
    }
    private func secondaryText(_ w: PowerCurveWindowValue?) -> String {
        guard let w else { return "" }
        return useWkg ? POSFormat.num(w.watts, "W", digits: 0) : POSFormat.num(w.wkg, "W/kg", digits: 2)
    }
    private func compactText(_ w: PowerCurveWindowValue?) -> String {
        guard let w else { return "—" }
        return useWkg ? POSFormat.num(w.wkg, "", digits: 2) : POSFormat.num(w.watts, "W", digits: 0)
    }
}

// MARK: - 2. Precomputed Ride Telemetry + Data-Driven Track Specs

enum RideTrackFilter: String, CaseIterable, Identifiable {
    case all = "全部", power = "功率", hr = "心率", cadence = "踏频", speed = "速度", altitude = "海拔"
    var id: String { rawValue }
}

private struct RideTrackSpec {
    let filter: RideTrackFilter
    let title: String
    let unit: String
    let color: Color
    let filled: Bool
    let zeroFloor: Bool
    let hasFlag: (RideTelemetrySummary) -> Bool
    let extract: (RideTelemetrySample) -> Double?

    static let all: [RideTrackSpec] = [
        RideTrackSpec(filter: .power, title: "功率", unit: "W", color: .purple, filled: true, zeroFloor: true,
                      hasFlag: { $0.has_power == true }, extract: \.watts),
        RideTrackSpec(filter: .hr, title: "心率", unit: "bpm", color: .pink, filled: false, zeroFloor: false,
                      hasFlag: { $0.has_hr == true }, extract: \.hr),
        RideTrackSpec(filter: .cadence, title: "踏频", unit: "rpm", color: .teal, filled: false, zeroFloor: true,
                      hasFlag: { $0.has_cadence == true }, extract: \.cad),
        RideTrackSpec(filter: .speed, title: "速度", unit: "km/h", color: .green, filled: false, zeroFloor: true,
                      hasFlag: { $0.has_speed == true }, extract: \.speed_kmh),
        RideTrackSpec(filter: .altitude, title: "海拔", unit: "m", color: .brown, filled: true, zeroFloor: false,
                      hasFlag: { $0.has_altitude == true }, extract: \.alt_m),
    ]
}

private struct PrecomputedTrack {
    let points: [(Int, Double)]
    let valueByIdx: [Int: Double]
    let maxVal: Double?
    let yDomain: ClosedRange<Double>
}

/// Precomputes all GCJ-02 coordinates and track arrays ONCE when telemetry loads (O(1) scrub lookups).
private struct PrecomputedRideTelemetry {
    let routeCoords: [CLLocationCoordinate2D]
    let sampleCoords: [CLLocationCoordinate2D?]
    let tracks: [RideTrackFilter: PrecomputedTrack]
    let xTicks: [Int]
    let xLabels: [Int: String]

    static func build(from payload: RideTelemetryPayload, ftp: Double?) -> PrecomputedRideTelemetry {
        let routeCoords = (payload.route ?? []).compactMap { pair -> CLLocationCoordinate2D? in
            guard pair.count >= 2 else { return nil }
            return ChinaCoordTransform.toMapKitCoordinate(lat: pair[0], lng: pair[1])
        }
        let samples = payload.samples
        let sampleCoords: [CLLocationCoordinate2D?] = samples.map { s in
            guard let la = s.lat, let lo = s.lng else { return nil }
            return ChinaCoordTransform.toMapKitCoordinate(lat: la, lng: lo)
        }
        var tracks: [RideTrackFilter: PrecomputedTrack] = [:]
        for spec in RideTrackSpec.all where spec.hasFlag(payload.summary) {
            var pts: [(Int, Double)] = []
            var byIdx: [Int: Double] = [:]
            var minV = Double.infinity, maxV = -Double.infinity
            for s in samples {
                if let v = spec.extract(s) {
                    pts.append((s.idx, v))
                    byIdx[s.idx] = v
                    if v < minV { minV = v }
                    if v > maxV { maxV = v }
                }
            }
            let ref = spec.filter == .power ? ftp : nil
            if let ref { minV = min(minV, ref); maxV = max(maxV, ref) }
            let lo = spec.zeroFloor ? 0.0 : max(0, (minV.isFinite ? minV : 0) - 10)
            let hi = max((maxV.isFinite ? maxV : 100) * 1.08, lo + 10)
            tracks[spec.filter] = PrecomputedTrack(points: pts, valueByIdx: byIdx, maxVal: pts.isEmpty ? nil : maxV, yDomain: lo...hi)
        }
        let xTicks = ChartPalette.sparseIndices(count: samples.count, maxTicks: 4)
        var xLabels: [Int: String] = [:]
        for idx in xTicks where idx >= 0 && idx < samples.count {
            let s = samples[idx]
            if let km = s.dist_km { xLabels[idx] = String(format: "%.0fkm", km) }
            else if let m = s.t_min { xLabels[idx] = "\(Int(m.rounded()))m" }
        }
        return PrecomputedRideTelemetry(routeCoords: routeCoords, sampleCoords: sampleCoords, tracks: tracks, xTicks: xTicks, xLabels: xLabels)
    }
}

// MARK: - 3. Ride Telemetry Sheet

struct RideTelemetrySheet: View {
    @Environment(SyncEngine.self) var engine
    let request: RideSheetRequest
    let ftp: Double?

    @State private var payload: RideTelemetryPayload?
    @State private var prepared: PrecomputedRideTelemetry?
    @State private var fromCache = false
    @State private var isLoading = true
    @State private var errorMsg: String?
    @State private var selectedIdx: Int?
    @State private var trackFilter: RideTrackFilter = .all
    @State private var useSatellite = false

    private var clampedIdx: Int? {
        guard let idx = selectedIdx, let count = payload?.samples.count, count > 0 else { return nil }
        return min(max(0, idx), count - 1)
    }
    private var selectedSample: RideTelemetrySample? { clampedIdx.flatMap { payload?.samples[$0] } }
    private var activeCoord: CLLocationCoordinate2D? { clampedIdx.flatMap { prepared?.sampleCoords[$0] } }

    var body: some View {
        POSSheet(title: payload?.summary.name ?? request.title) {
            if fromCache { StatusPill(text: "已缓存", color: .green) }
        } content: {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if isLoading {
                        VStack(spacing: POSSpace.m) {
                            ProgressView()
                            Text("正在加载骑行轨迹与数据…").font(.footnote).foregroundStyle(.secondary)
                        }.frame(maxWidth: .infinity).padding(.top, 72)
                    } else if let err = errorMsg {
                        POSEmptyState(title: "暂时无法加载这次骑行", systemImage: "bicycle", message: err)
                    } else if let data = payload, let prep = prepared {
                        rideContent(data, prep: prep)
                    }
                }
                .padding(.horizontal, POSSpace.l).padding(.vertical, POSSpace.m)
            }
            .background(POSTheme.canvas)
            .task {
                isLoading = true
                let res = await engine.fetchRideTelemetry(activityId: request.activityId)
                if let p = res.payload {
                    let ftpVal = ftp
                    let built = await Task.detached(priority: .userInitiated) {
                        PrecomputedRideTelemetry.build(from: p, ftp: ftpVal)
                    }.value
                    payload = p; prepared = built
                }
                fromCache = res.fromCache; errorMsg = res.error; isLoading = false
            }
        }
    }

    @ViewBuilder
    private func rideContent(_ data: RideTelemetryPayload, prep: PrecomputedRideTelemetry) -> some View {
        let sum = data.summary
        if sum.has_gps == true, prep.routeCoords.count >= 2 {
            RideGPSMapCard(coords: prep.routeCoords, activeCoord: activeCoord, useSatellite: $useSatellite)
        }

        POSCard {
            VStack(alignment: .leading, spacing: POSSpace.m) {
                HStack {
                    Text("\(sum.date.map(POSDates.shortDate) ?? "") · \(formatDuration(sum.duration_sec))")
                        .font(.subheadline.monospacedDigit()).foregroundStyle(.secondary)
                    Spacer()
                    if let tss = sum.tss { StatusPill(text: "\(Int(tss.rounded())) TSS", color: .orange) }
                }
                POSMetricGrid(columns: 4) {
                    POSStatTile(label: "NP", value: POSFormat.num(sum.normalized_power, "W", digits: 0), tint: .purple)
                    POSStatTile(label: "平均功率", value: POSFormat.num(sum.avg_power, "W", digits: 0), tint: .purple)
                    POSStatTile(label: "平均心率", value: POSFormat.num(sum.avg_hr, "bpm", digits: 0), tint: .pink)
                    POSStatTile(label: "平均踏频", value: POSFormat.num(sum.avg_cadence, "rpm", digits: 0), tint: .teal)
                    POSStatTile(label: "平均速度", value: POSFormat.num(sum.avg_speed_kmh, "km/h", digits: 1), tint: .green)
                    POSStatTile(label: "距离", value: POSFormat.num(sum.distance_km, "km", digits: 1))
                    POSStatTile(label: "爬升", value: POSFormat.num(sum.elevation_m, "m", digits: 0), tint: .brown)
                    POSStatTile(label: "有氧解耦", value: POSFormat.num(sum.decoupling, "%", digits: 1))
                }
            }
        }

        POSCard {
            VStack(alignment: .leading, spacing: POSSpace.m) {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: POSSpace.xs) {
                        ForEach(RideTrackFilter.allCases) { f in
                            POSChip(title: f.rawValue, isSelected: trackFilter == f) { trackFilter = f }
                        }
                    }
                }
                scrubBanner
                let visibleSpecs = RideTrackSpec.all.filter {
                    (trackFilter == .all || trackFilter == $0.filter) && prep.tracks[$0.filter] != nil
                }
                let h: CGFloat = trackFilter == .all ? 100 : 220
                ForEach(visibleSpecs, id: \.filter) { spec in
                    if let track = prep.tracks[spec.filter] {
                        RideSingleTrackChart(
                            spec: spec, track: track,
                            refLine: spec.filter == .power ? ftp : nil,
                            sampleCount: data.samples.count,
                            xTicks: prep.xTicks, xLabels: prep.xLabels,
                            selectedIdx: $selectedIdx, height: h,
                            showXAxis: spec.filter == visibleSpecs.last?.filter
                        )
                    }
                }
            }
        }
    }

    @ViewBuilder
    private var scrubBanner: some View {
        if let s = selectedSample {
            VStack(alignment: .leading, spacing: POSSpace.xs) {
                Text("\(formatMinutes(s.t_min)) · \(s.dist_km.map { String(format: "%.1f km", $0) } ?? "")")
                    .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                HStack(spacing: POSSpace.m) {
                    if let w = s.watts { Text("\(Int(w.rounded())) W") }
                    if let hr = s.hr { Text("\(Int(hr.rounded())) bpm") }
                    if let cad = s.cad { Text("\(Int(cad.rounded())) rpm") }
                    if let spd = s.speed_kmh { Text(String(format: "%.1f km/h", spd)) }
                    if let alt = s.alt_m { Text("\(Int(alt.rounded())) m") }
                }
                .font(.subheadline.monospacedDigit().weight(.semibold)).foregroundStyle(.primary)
                .lineLimit(1).minimumScaleFactor(0.75)
            }
            .padding(POSSpace.s).frame(maxWidth: .infinity, alignment: .leading)
            .background(POSTheme.nestedSurface, in: RoundedRectangle(cornerRadius: POSRadius.control, style: .continuous))
            .accessibilityElement(children: .combine)
        } else {
            HStack {
                Text("功率 · 心率 · 踏频 · 速度 · 海拔").font(.footnote.weight(.medium)).foregroundStyle(.secondary)
                Spacer()
                Text("拖动曲线，地图同步定位").font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func formatDuration(_ sec: Int?) -> String {
        guard let sec, sec > 0 else { return "—" }
        let h = sec / 3600, m = (sec % 3600) / 60
        return h > 0 ? "\(h) 小时 \(m) 分" : "\(m) 分钟"
    }

    private func formatMinutes(_ mins: Double?) -> String {
        guard let mins else { return "—" }
        let total = Int((mins * 60).rounded())
        return String(format: "%d:%02d", total / 3600, (total % 3600) / 60)
    }
}

private struct RideGPSMapCard: View {
    let coords: [CLLocationCoordinate2D]
    let activeCoord: CLLocationCoordinate2D?
    @Binding var useSatellite: Bool

    var body: some View {
        ZStack {
            Map {
                MapPolyline(coordinates: coords).stroke(Color.orange, style: StrokeStyle(lineWidth: 4, lineCap: .round, lineJoin: .round))
                if let start = coords.first {
                    Annotation("", coordinate: start) { Circle().fill(.green).frame(width: 11, height: 11).overlay(Circle().stroke(.white, lineWidth: 2)) }
                }
                if let end = coords.last {
                    Annotation("", coordinate: end) { Circle().fill(.red).frame(width: 11, height: 11).overlay(Circle().stroke(.white, lineWidth: 2)) }
                }
                if let cur = activeCoord {
                    Annotation("", coordinate: cur) {
                        Circle().fill(.blue).frame(width: 15, height: 15).overlay(Circle().stroke(.white, lineWidth: 3)).shadow(radius: 3)
                    }
                }
            }
            .mapStyle(useSatellite ? .hybrid : .standard)
            .frame(height: 240).clipShape(RoundedRectangle(cornerRadius: POSRadius.card, style: .continuous))
            .accessibilityLabel("骑行路线地图")

            VStack {
                HStack {
                    Spacer()
                    Button { POSHaptic.light(); useSatellite.toggle() } label: {
                        Text(useSatellite ? "标准地图" : "卫星地图").font(.footnote.weight(.semibold))
                            .padding(.horizontal, POSSpace.m).padding(.vertical, 6)
                            .background(.regularMaterial, in: Capsule()).frame(minHeight: 44).contentShape(Rectangle())
                    }.buttonStyle(.plain)
                }
                Spacer()
                HStack {
                    HStack(spacing: POSSpace.s) {
                        LegendDot(color: .green, text: "起点"); LegendDot(color: .red, text: "终点")
                        if activeCoord != nil { LegendDot(color: .blue, text: "当前位置") }
                    }
                    .font(.caption.weight(.medium)).padding(.horizontal, 10).padding(.vertical, 5)
                    .background(.regularMaterial, in: Capsule())
                    Spacer()
                }
            }.padding(10)
        }
    }
}

private struct RideSingleTrackChart: View {
    let spec: RideTrackSpec
    let track: PrecomputedTrack
    let refLine: Double?
    let sampleCount: Int
    let xTicks: [Int]
    let xLabels: [Int: String]
    @Binding var selectedIdx: Int?
    let height: CGFloat
    let showXAxis: Bool

    private func fmt(_ v: Double) -> String { spec.unit == "km/h" ? String(format: "%.1f", v) : "\(Int(v.rounded()))" }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                POSDot(color: spec.color, size: 7)
                Text(spec.title).font(.footnote.weight(.semibold)).foregroundStyle(.secondary)
                if let refLine { Text("· 虚线 FTP \(Int(refLine))W").font(.caption).foregroundStyle(.secondary) }
                Spacer()
                if let idx = selectedIdx, let cur = track.valueByIdx[idx] {
                    Text("\(fmt(cur)) \(spec.unit)").font(.footnote.monospacedDigit().weight(.semibold)).foregroundStyle(.primary)
                } else if let mx = track.maxVal {
                    Text("峰值 \(fmt(mx)) \(spec.unit)").font(.footnote.monospacedDigit()).foregroundStyle(.secondary)
                }
            }

            if !track.points.isEmpty {
                Chart {
                    if let refLine {
                        RuleMark(y: .value("参考", refLine))
                            .lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4])).foregroundStyle(.secondary.opacity(0.6))
                    }
                    ForEach(track.points, id: \.0) { idx, val in
                        if spec.filled { AreaMark(x: .value("点", idx), y: .value("值", val)).foregroundStyle(spec.color.opacity(0.12)) }
                        LineMark(x: .value("点", idx), y: .value("值", val)).foregroundStyle(spec.color).lineStyle(StrokeStyle(lineWidth: 1.8))
                    }
                    if let sel = selectedIdx {
                        RuleMark(x: .value("选中", sel)).foregroundStyle(Color.secondary.opacity(0.7)).lineStyle(StrokeStyle(lineWidth: 1, dash: [2, 2]))
                    }
                }
                .chartYScale(domain: track.yDomain)
                .chartXScale(domain: 0...max(1, sampleCount - 1))
                .chartXAxis { ChartPalette.intXAxis(ticks: xTicks) { xLabels[$0] ?? "" } }
                .chartXAxis(showXAxis ? .visible : .hidden)
                .chartXSelection(value: $selectedIdx)
                .frame(height: height)
                .accessibilityLabel("\(spec.title)曲线")
                .accessibilityValue(track.maxVal.map { "峰值 \(Int($0.rounded())) \(spec.unit)" } ?? "")
            }
        }
    }
}
