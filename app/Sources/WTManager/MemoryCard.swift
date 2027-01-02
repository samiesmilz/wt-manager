import SwiftUI
import WTManagerKit

/// What holds this Mac's memory, and the simulators that can be switched off
/// from here. Everything else is closed in its own window.
struct MemoryCard: View {
    @ObservedObject var store: Store
    let memory: MemoryReport
    let wide: Bool
    @State private var pending: MemoryReport.Simulator?
    private static let inks: [Color] = [Palette.brand, Palette.rust, Palette.reclaim, Palette.status("draft"), Palette.risk]

    private var top: [MemoryReport.App] { Array(memory.apps.filter { $0.name != "macOS" }.prefix(wide ? 5 : 4)) }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Columns(wide: wide && !memory.simulators.isEmpty, weights: [2, 1]) {
                card
                if !memory.simulators.isEmpty { simulators }
            }
            if let note = store.memoryNote {
                Text(note).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
            }
        }
        .confirmationDialog("Shut down \(pending?.name ?? "")?",
                            isPresented: Binding(get: { pending != nil }, set: { if !$0 { pending = nil } }),
                            titleVisibility: .visible, presenting: pending) { sim in
            Button("Shut down") { store.shutDown(sim); pending = nil }
            Button("Cancel", role: .cancel) { pending = nil }
        } message: { _ in
            Text("A test or a build using it right now will stop. Its apps and sign-ins stay, and it starts again when you open it.")
        }
    }

    /// The biggest users against all there is. They can add up to more than
    /// the memory, since some of it has moved to the disk.
    private var card: some View {
        let apps = top, sum = apps.reduce(0) { $0 + $1.bytes }, all = max(memory.ram, sum, 1)
        return GridCard(title: memory.short ? "Short of memory" : "Memory",
                        fact: MemoryReport.size(memory.ram) + (memory.short ? " and \(MemoryReport.size(memory.swap)) moved to the disk" : ""),
                        factInk: memory.short ? Palette.riskInk : Palette.muted) {
            GeometryReader { geo in
                HStack(spacing: 2) {
                    ForEach(Array(apps.enumerated()), id: \.element.id) { i, a in
                        Rectangle().fill(Self.inks[i % Self.inks.count])
                            .frame(width: max(2, (geo.size.width - 12) * CGFloat(a.bytes) / CGFloat(all)))
                    }
                    Rectangle().fill(Palette.track)
                }
            }
            .frame(height: 12).clipShape(Capsule()).accessibilityHidden(true)
            .padding(.top, 2).padding(.bottom, 14)
            Across(gap: 14) {
                ForEach(Array(apps.enumerated()), id: \.element.id) { i, a in
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 6) {
                            RoundedRectangle(cornerRadius: 3).fill(Self.inks[i % Self.inks.count]).frame(width: 9, height: 9)
                            Text(a.name).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                                .lineLimit(1).truncationMode(.tail).help(a.name)
                        }
                        Text(MemoryReport.size(a.bytes)).font(.system(size: TypeScale.title, weight: .bold)).monospacedDigit().lineLimit(1)
                        if a.bytes >= 1 << 30, !a.tip.isEmpty, !(a.name == "iPhone simulators" && !memory.simulators.isEmpty) {
                            Text(a.tip).font(.system(size: TypeScale.caption)).foregroundStyle(Palette.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .topLeading)
                    .accessibilityElement(children: .combine)
                }
            }
            if memory.short {
                Text("Using the disk as memory is much slower. Closing something big helps most.")
                    .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                    .fixedSize(horizontal: false, vertical: true).padding(.top, 12)
            }
        }
    }

    private var simulators: some View {
        GridCard(title: "Simulators that are on", fact: "\(memory.simulators.count)") {
            ForEach(memory.simulators) { sim in
                let busy = store.shuttingDown.contains(sim.udid)
                CardLine(title: sim.name, detail: sim.bytes > 0 ? MemoryReport.size(sim.bytes) : sim.system) {
                    Button(busy ? "Shutting down…" : "Shut down") { pending = sim }.disabled(busy)
                        .help(sim.system).accessibilityLabel("Shut down \(sim.name)")
                }
            }
        }
    }
}
