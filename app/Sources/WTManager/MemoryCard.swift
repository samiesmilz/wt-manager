import SwiftUI
import WTManagerKit

/// What holds this Mac's memory, and the simulators that can be switched off
/// from here. Everything else is closed in its own window.
struct MemoryCard: View {
    @ObservedObject var store: Store
    let memory: MemoryReport
    @State private var pending: MemoryReport.Simulator?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            GroupLabel("Memory")
            CardBox {
                VStack(alignment: .leading, spacing: 4) {
                    Text(memory.short ? "This Mac is short of memory" : "Memory is fine")
                        .font(.system(size: TypeScale.section, weight: .semibold))
                        .foregroundStyle(memory.short ? Palette.riskInk : Color.primary)
                    Text(memory.short
                         ? "It has \(MemoryReport.size(memory.ram)) and moved \(MemoryReport.size(memory.swap)) more to the disk, which is much slower. Closing something big below helps most."
                         : "It has \(MemoryReport.size(memory.ram)). These use the most.")
                        .font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 20).padding(.top, 16).padding(.bottom, 12)
                ForEach(memory.apps.filter { $0.name != "macOS" }.prefix(memory.short ? 6 : 4)) { app in
                    Hairline().padding(.horizontal, 20)
                    line(MemoryReport.size(app.bytes), app.name, app.bytes >= 1 << 30 && !(app.name == "iPhone simulators" && !memory.simulators.isEmpty) ? app.tip : "") { EmptyView() }
                    if app.name == "iPhone simulators" {
                        ForEach(memory.simulators) { sim in
                            line("", sim.name + (sim.bytes > 0 ? " · " + MemoryReport.size(sim.bytes) : ""), "") {
                                let busy = store.shuttingDown.contains(sim.udid)
                                Button(busy ? "Shutting down…" : "Shut down") { pending = sim }.disabled(busy)
                                    .help(sim.system).accessibilityLabel("Shut down \(sim.name)")
                            }
                        }
                    }
                }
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

    private func line<B: View>(_ amount: String, _ title: String, _ detail: String, @ViewBuilder button: () -> B) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 14) {
            Text(amount).font(.system(size: TypeScale.body, weight: .semibold)).monospacedDigit()
                .frame(width: 64, alignment: .trailing)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: TypeScale.body, weight: amount.isEmpty ? .regular : .medium))
                    .lineLimit(1).truncationMode(.middle)
                if !detail.isEmpty {
                    Text(detail).font(.system(size: TypeScale.secondary)).foregroundStyle(Palette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 8)
            button().buttonStyle(.wt(.quiet))
        }
        .padding(.horizontal, 20).padding(.vertical, amount.isEmpty ? 4 : 10)
    }
}
