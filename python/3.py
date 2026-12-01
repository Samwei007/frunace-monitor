import serial
import time
import struct
import sys
from datetime import datetime


class AIBUSMultiInstrumentMonitor:
    def __init__(self, port='COM3', baudrate=9600, addresses=[1]):
        """
        初始化宇电AIBUS多台控温仪监控器
        
        Args:
            port: 串口号，如 'COM3' 或 '/dev/ttyUSB0'
            baudrate: 波特率，默认9600
            addresses: 仪表地址列表，默认[1]
        """
        self.port = port
        self.baudrate = baudrate
        self.addresses = addresses
        self.ser = None
        self.retry_seconds = 0      # >0 时，端口被占用会在这段时间内反复重试
        self.dpt_values = {}  # 存储各地址的小数点位置参数

    def connect(self):
        """连接串口（端口被占用时按 self.retry_seconds 重试）"""
        deadline = time.time() + self.retry_seconds
        while True:
            try:
                self.ser = serial.Serial(
                    port=self.port,
                    baudrate=self.baudrate,
                    bytesize=serial.EIGHTBITS,
                    parity=serial.PARITY_NONE,
                    stopbits=serial.STOPBITS_ONE,
                    timeout=0.4,
                    write_timeout=1.0
                )
                print(f"成功连接到串口 {self.port}")
                break
            except serial.SerialException as e:
                # 注意: pyserial 不会抛 PermissionError，而是 SerialException
                # 消息形如 "could not open port 'COM3': PermissionError(13, '拒绝访问。')"
                msg = str(e)
                busy = ("PermissionError" in msg) or ("拒绝访问" in msg) or ("Access is denied" in msg)
                if busy and time.time() < deadline:
                    time.sleep(0.2)
                    continue
                if busy:
                    print(f"连接串口失败: {self.port} 被其它程序占用")
                    print("  常见占用方: biz-sf 服务(每 37s 抢一次)、VS Code 串口监视器、LabVIEW、AIFCS")
                    print("  解决办法: 停掉占用方，或加参数 --wait 120 等它放出空档")
                else:
                    print(f"连接串口失败: {e}")
                return False

        # 为每个地址读取小数点位置参数
        # 注意: 这段失败时必须关掉已打开的端口，否则端口会泄漏
        try:
            for addr in self.addresses:
                self.read_dpt_parameter_for_address(addr)
        except Exception as e:
            print(f"读取 dPt 过程出错，已关闭串口: {e}")
            if self.ser and self.ser.is_open:
                self.ser.close()
            return False
        return True

    def disconnect(self):
        """断开串口连接"""
        if self.ser and self.ser.is_open:
            self.ser.close()
            print("串口连接已关闭")

    def calculate_checksum(self, address, command, param, data_low=0, data_high=0):
        """计算校验码"""
        if command == 0x43:  # 写指令
            value = data_low + (data_high << 8)
            checksum_data = param * 256 + command + value + address
        else:  # 读指令 (0x52)
            checksum_data = param * 256 + command + address

        checksum = checksum_data & 0xFFFF
        return checksum & 0xFF, (checksum >> 8) & 0xFF

    def build_command(self, address, command, param, data_low=0, data_high=0):
        """构建指令"""
        addr_byte = address + 0x80  # 地址代号 = 地址 + 80H
        low_c, high_c = self.calculate_checksum(address, command, param, data_low, data_high)

        command_bytes = bytes([
            addr_byte, addr_byte,  # 两个相同的地址字节
            command,               # 指令代码
            param,                 # 参数代号
            data_low, data_high,   # 数据低字节和高字节
            low_c, high_c          # 校验码低字节和高字节
        ])
        return command_bytes

    def send_command(self, address, command_bytes, wait_time=0.1):
        """发送指令并接收响应"""
        try:
            if not self.ser or not self.ser.is_open:
                print(f"地址 {address}: 串口未连接")
                return None

            self.ser.reset_input_buffer()  # 清空输入缓冲区
            self.ser.write(command_bytes)
            time.sleep(wait_time)  # 等待响应

            response = self.ser.read(10)  # 读取10字节响应
            if len(response) == 10:
                return response
            else:
                print(f"地址 {address}: 响应数据不完整，收到 {len(response)} 字节")
                return None
        except Exception as e:
            print(f"地址 {address}: 发送指令失败: {e}")
            return None

    def read_dpt_parameter_for_address(self, address):
        """为指定地址读取小数点位置参数"""
        command = self.build_command(address, 0x52, 0x0C)  # 读dPt参数(0CH)
        response = self.send_command(address, command)

        if response:
            param_value = response[6] + (response[7] << 8)
            self.dpt_values[address] = param_value
            print(f"地址 {address}: 读取到小数点位置参数: {param_value}")
        else:
            print(f"地址 {address}: 读取小数点位置参数失败，使用默认值 128")
            self.dpt_values[address] = 128  # 默认小数点位置

    def read_pv_sv_for_address(self, address):
        """读取指定地址的PV和SV值"""
        command = self.build_command(address, 0x52, 0x00)  # 读给定值（返回含PV/SV）
        # print(f"地址 {address}: 发送指令: {command.hex()}")
        response = self.send_command(address, command)

        if response:
            pv_raw = response[0] + (response[1] << 8)
            sv_raw = response[2] + (response[3] << 8)

            # 处理有符号数
            if pv_raw > 32767: pv_raw -= 65536
            if sv_raw > 32767: sv_raw -= 65536

            # 根据对应地址的dPt值转换为实际温度
            dpt = self.dpt_values.get(address, 128)
            divisor = 10 if dpt >= 128 else 1

            pv = pv_raw / divisor
            sv = sv_raw / divisor

            return pv, sv
        return None, None

    def monitor_multiple_instruments(self, duration=60, interval=5):
        """监控多台仪器的PV和SV值"""
        if not self.connect():
            return

        print(f"开始监控 {len(self.addresses)} 台仪器 (地址 {self.addresses})，间隔: {interval}秒，总时长: {duration}秒")
        print("时间戳", end="")
        for addr in self.addresses:
            print(f"\t地址{addr}PV(°C)\t地址{addr}SV(°C)", end="")
        print()
        print("-" * (10 + len(self.addresses) * 20))

        start_time = time.time()

        try:
            while time.time() - start_time < duration:
                current_time = datetime.now().strftime("%H:%M:%S")
                print(current_time, end="")

                for addr in self.addresses:
                    pv, sv = self.read_pv_sv_for_address(addr)
                    if pv is not None and sv is not None:
                        print(f"\t{pv:.1f}\t\t{sv:.1f}", end="")
                    else:
                        print(f"\t--\t\t--", end="")

                print()  # 换行
                time.sleep(interval)

        except KeyboardInterrupt:
            print("\n监控被用户中断")
        finally:
            self.disconnect()

    def read_all_instruments_once(self):
        """一次性读取所有仪器的PV和SV值"""
        if not self.connect():
            return

        print(f"读取 {len(self.addresses)} 台仪器 (地址 {self.addresses}) 的当前PV和SV值:")
        print("地址", "\tPV(°C)", "\tSV(°C)")
        print("-" * 30)

        try:
            for addr in self.addresses:
                pv, sv = self.read_pv_sv_for_address(addr)
                if pv is not None and sv is not None:
                    print(f"{addr}\t{pv:.1f}\t{sv:.1f}")
                else:
                    print(f"{addr}\t--\t--")
        finally:
            self.disconnect()


def main():
    # 创建监控器，监控地址1-8的仪器
    monitor = AIBUSMultiInstrumentMonitor(
        port='COM3',           # 修改为您的串口号
        baudrate=9600,         # 修改为您的波特率
        addresses=list(range(1, 9))  # 地址1-8
    )

    # --wait N：端口被占用时最多等 N 秒（biz-sf 服务每 37s 会抢一次 COM3）
    if "--wait" in sys.argv:
        monitor.retry_seconds = float(sys.argv[sys.argv.index("--wait") + 1])

    # 一次性读取所有仪器的当前值
    print("=== 一次性读取所有仪器当前值 ===")
    monitor.read_all_instruments_once()

    # 持续监控
    print("\n=== 开始持续监控 (按 Ctrl+C 停止) ===")
    monitor.monitor_multiple_instruments(duration=300, interval=3)  # 监控5分钟，每3秒一次


if __name__ == "__main__":
    main()



