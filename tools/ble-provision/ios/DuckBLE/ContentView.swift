import SwiftUI

struct ContentView: View {
    @StateObject private var ble = DuckBLE()
    @State private var password = ""

    var body: some View {
        NavigationStack {
            List {
                Section("小鸭") {
                    if let name = ble.connectedName {
                        HStack {
                            Text(name)
                            Spacer()
                            Text("已连接").foregroundStyle(.green)
                        }
                        Button("断开") { ble.disconnect() }
                            .foregroundStyle(.red)
                    } else {
                        Button {
                            ble.startScan()
                        } label: {
                            Label(ble.scanning ? "正在扫描..." : "扫描附近的小鸭", systemImage: "antenna.radiowaves.left.and.right")
                        }
                        .disabled(ble.scanning)

                        ForEach(ble.devices) { device in
                            Button {
                                ble.connect(device)
                            } label: {
                                HStack {
                                    Text(device.name)
                                    Spacer()
                                    Image(systemName: "chevron.right").foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                }

                if ble.connectedName != nil {
                    Section("Wi-Fi") {
                        Button {
                            ble.scanWifi()
                        } label: {
                            Label("扫描附近的 Wi-Fi", systemImage: "wifi")
                        }
                        .disabled(ble.busy)

                        ForEach(ble.networks) { network in
                            Button {
                                ble.select(network.ssid)
                            } label: {
                                HStack {
                                    Text(network.ssid)
                                    Spacer()
                                    Text("\(network.rssi) dBm")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                    if ble.selectedSSID == network.ssid {
                                        Image(systemName: "checkmark").foregroundStyle(.blue)
                                    }
                                }
                            }
                        }

                        SecureField("Wi-Fi 密码", text: $password)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()

                        Button {
                            if let ssid = ble.selectedSSID {
                                ble.connectWifi(ssid, password: password)
                            }
                        } label: {
                            Text(ble.busy ? "正在处理..." : "连接")
                                .frame(maxWidth: .infinity)
                        }
                        .disabled(ble.busy || ble.selectedSSID == nil)

                        Text("连接成功后，鸭子会切换到新网络；打开它屏幕上显示的 IP:9527 即可控制。密码错误时板子会自动回滚到原网络。")
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                    }
                }

                Section("状态") {
                    Text(ble.status)
                    if ble.busy {
                        ProgressView()
                    }
                    if let error = ble.lastError {
                        Text(error).foregroundStyle(.red)
                        Button("知道了") { ble.clearError() }
                    }
                }
            }
            .navigationTitle("小鸭配网")
        }
        .onAppear { ble.startScan() }
    }
}

#Preview {
    ContentView()
}
