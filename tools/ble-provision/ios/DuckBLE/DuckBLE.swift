import Foundation
import CoreBluetooth

struct DuckDevice: Identifiable {
    let id: UUID
    let name: String
    let peripheral: CBPeripheral
}

final class DuckBLE: NSObject, ObservableObject {
    static let serviceUUID = CBUUID(string: "0000FFFF-0000-1000-8000-00805F9B34FB")
    static let writeUUID = CBUUID(string: "0000FF01-0000-1000-8000-00805F9B34FB")
    static let notifyUUID = CBUUID(string: "0000FF02-0000-1000-8000-00805F9B34FB")

    @Published private(set) var devices: [DuckDevice] = []
    @Published private(set) var networks: [WifiNetwork] = []
    @Published private(set) var scanning = false
    @Published private(set) var busy = false
    @Published private(set) var connectedName: String?
    @Published private(set) var selectedSSID: String?
    @Published private(set) var status = "点击扫描附近的鸭子"
    @Published private(set) var lastError: String?

    private var central: CBCentralManager!
    private var peripheral: CBPeripheral?
    private var writeCharacteristic: CBCharacteristic?
    private var notifyCharacteristic: CBCharacteristic?
    private var session = BluFiSession()
    private var requestToken = 0

    override init() {
        super.init()
        central = CBCentralManager(delegate: self, queue: .main)
    }

    // MARK: - User actions

    func startScan() {
        guard central.state == .poweredOn else {
            status = stateText(central.state)
            return
        }
        devices = []
        scanning = true
        status = "正在扫描 XGO-Duck..."
        central.scanForPeripherals(withServices: nil,
                                   options: [CBCentralManagerScanOptionAllowDuplicatesKey: false])
        DispatchQueue.main.asyncAfter(deadline: .now() + 8) { [weak self] in
            self?.stopScan()
        }
    }

    func stopScan() {
        central.stopScan()
        scanning = false
        if connectedName == nil {
            status = devices.isEmpty ? "没有找到小鸭，确认它已开机并在附近" : "找到 \(devices.count) 台设备，点击连接"
        }
    }

    func connect(_ device: DuckDevice) {
        lastError = nil
        peripheral = device.peripheral
        central.stopScan()
        scanning = false
        status = "正在连接 \(device.name)..."
        central.connect(device.peripheral, options: nil)
    }

    func disconnect() {
        if let peripheral {
            central.cancelPeripheralConnection(peripheral)
        }
    }

    func scanWifi() {
        guard writeCharacteristic != nil else {
            lastError = "还没有连接小鸭"
            return
        }
        networks = []
        selectedSSID = nil
        lastError = nil
        busy = true
        status = "正在扫描 Wi-Fi..."
        let token = beginRequest()
        write(kind: BluFiKind.ctrl, subtype: BluFiSubtype.scan)
        scheduleTimeout(token: token, seconds: 20, message: "扫描 Wi-Fi 超时，请重试")
    }

    func select(_ ssid: String) {
        selectedSSID = ssid
    }

    func connectWifi(_ ssid: String, password: String) {
        guard writeCharacteristic != nil else {
            lastError = "还没有连接小鸭"
            return
        }
        lastError = nil
        busy = true
        status = "正在连接 \(ssid)...（热点可能短暂断开）"
        let token = beginRequest()
        write(kind: BluFiKind.data, subtype: BluFiSubtype.ssid, payload: Array(ssid.utf8))
        write(kind: BluFiKind.data, subtype: BluFiSubtype.password, payload: Array(password.utf8))
        write(kind: BluFiKind.ctrl, subtype: BluFiSubtype.connect)
        scheduleTimeout(token: token, seconds: 35, message: "连接超时；如果密码错误，鸭子会自动回滚到原网络")
    }

    func clearError() {
        lastError = nil
    }

    func readStatus() {
        guard writeCharacteristic != nil else { return }
        let token = beginRequest()
        busy = true
        write(kind: BluFiKind.ctrl, subtype: BluFiSubtype.status)
        scheduleTimeout(token: token, seconds: 8, message: "没有收到 Wi-Fi 状态")
    }

    // MARK: - Helpers

    private func beginRequest() -> Int {
        requestToken += 1
        return requestToken
    }

    private func scheduleTimeout(token: Int, seconds: Double, message: String) {
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds) { [weak self] in
            guard let self, self.requestToken == token, self.busy else { return }
            self.busy = false
            self.lastError = message
        }
    }

    private func write(kind: UInt8, subtype: UInt8, payload: [UInt8] = []) {
        guard let peripheral, let writeCharacteristic else { return }
        let data = session.build(kind: kind, subtype: subtype, payload: payload)
        peripheral.writeValue(data, for: writeCharacteristic, type: .withResponse)
    }

    private func handle(_ event: BluFiEvent) {
        switch event {
        case .wifiList(let list):
            guard busy else { return }
            networks = list.sorted { $0.rssi > $1.rssi }
            busy = false
            requestToken += 1
            status = list.isEmpty ? "没有扫描到 Wi-Fi" : "找到 \(list.count) 个网络，选择一个"
        case .wifiState(let connected):
            guard busy else { return }
            busy = false
            requestToken += 1
            if connected {
                status = "Wi-Fi 已连接。打开鸭子屏幕上的 IP:9527 即可控制"
                lastError = nil
            } else {
                lastError = "Wi-Fi 连接失败：密码错误、信号太弱，或该网络不可用。鸭子已回滚到原来的网络。"
                status = "连接失败"
            }
        case .error(let message):
            busy = false
            lastError = message
        case .identity:
            break
        }
    }

    private func stateText(_ state: CBManagerState) -> String {
        switch state {
        case .poweredOn: return "蓝牙已就绪"
        case .poweredOff: return "请打开手机蓝牙"
        case .unauthorized: return "蓝牙权限被拒绝，请到设置里允许 DuckBLE 使用蓝牙"
        case .unsupported: return "这台设备不支持蓝牙"
        case .resetting: return "蓝牙正在重置"
        @unknown default: return "蓝牙状态未知"
        }
    }
}

// MARK: - CBCentralManagerDelegate

extension DuckBLE: CBCentralManagerDelegate {
    func centralManagerDidUpdateState(_ central: CBCentralManager) {
        status = stateText(central.state)
        if central.state == .poweredOn, devices.isEmpty, connectedName == nil {
            startScan()
        }
    }

    func centralManager(_ central: CBCentralManager, didDiscover peripheral: CBPeripheral,
                        advertisementData: [String: Any], rssi RSSI: NSNumber) {
        let advertised = advertisementData[CBAdvertisementDataLocalNameKey] as? String
        let name = advertised ?? peripheral.name ?? ""
        guard name.hasPrefix("XGO-Duck") else { return }
        guard !devices.contains(where: { $0.id == peripheral.identifier }) else { return }
        devices.append(DuckDevice(id: peripheral.identifier, name: name, peripheral: peripheral))
        status = "找到 \(devices.count) 台设备，点击连接"
    }

    func centralManager(_ central: CBCentralManager, didConnect peripheral: CBPeripheral) {
        connectedName = peripheral.name
        status = "已连接，正在发现服务..."
        peripheral.delegate = self
        peripheral.discoverServices([Self.serviceUUID])
    }

    func centralManager(_ central: CBCentralManager, didFailToConnect peripheral: CBPeripheral,
                        error: Error?) {
        status = "连接失败"
        lastError = error?.localizedDescription ?? "无法连接小鸭，靠近一点再试"
    }

    func centralManager(_ central: CBCentralManager, didDisconnectPeripheral peripheral: CBPeripheral,
                        error: Error?) {
        connectedName = nil
        writeCharacteristic = nil
        notifyCharacteristic = nil
        busy = false
        status = "已断开，可以重新扫描"
    }
}

// MARK: - CBPeripheralDelegate

extension DuckBLE: CBPeripheralDelegate {
    func peripheral(_ peripheral: CBPeripheral, didDiscoverServices error: Error?) {
        if let error {
            lastError = error.localizedDescription
            return
        }
        guard let service = peripheral.services?.first(where: { $0.uuid == Self.serviceUUID }) else {
            lastError = "没有找到 BluFi 服务，确认板子上的配网服务在运行"
            return
        }
        peripheral.discoverCharacteristics([Self.writeUUID, Self.notifyUUID], for: service)
    }

    func peripheral(_ peripheral: CBPeripheral, didDiscoverCharacteristicsFor service: CBService,
                    error: Error?) {
        if let error {
            lastError = error.localizedDescription
            return
        }
        for characteristic in service.characteristics ?? [] {
            if characteristic.uuid == Self.writeUUID {
                writeCharacteristic = characteristic
            } else if characteristic.uuid == Self.notifyUUID {
                notifyCharacteristic = characteristic
                peripheral.setNotifyValue(true, for: characteristic)
            }
        }
    }

    func peripheral(_ peripheral: CBPeripheral,
                    didUpdateNotificationStateFor characteristic: CBCharacteristic, error: Error?) {
        if let error {
            lastError = "无法订阅蓝牙通知：\(error.localizedDescription)"
            return
        }
        if characteristic.isNotifying {
            status = "已连接，可以扫描 Wi-Fi"
            readStatus()
        }
    }

    func peripheral(_ peripheral: CBPeripheral, didUpdateValueFor characteristic: CBCharacteristic,
                    error: Error?) {
        guard error == nil, let data = characteristic.value else { return }
        if let event = session.feed(data) {
            handle(event)
        }
    }
}
