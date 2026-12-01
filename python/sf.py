import serial
import time
import struct
from datetime import datetime


class AIBUSProgramWriter:
    def __init__(self, port='COM3', baudrate=9600, address=1):
        """
        初始化宇电AIBUS多段程序写入器
        
        Args:
            port: 串口号，如 'COM3' 或 '/dev/ttyUSB0'
            baudrate: 波特率，默认9600
            address: 仪表地址，默认1
        """
        self.port = port
        self.baudrate = baudrate
        self.address = address
        self.ser = None
        self.dpt_value = None  # 小数点位置参数

        # 参数代号定义 (根据说明书第20/29页内部参数表)
        self.PARAM_SETPOINT = 0x00          # 给定值（非程序模式下的SV）
        self.PARAM_PROGRAM_SEGMENTS = 0x2F  # Pno: 程序段数 (47)
        self.PARAM_ON_POWER_UP = 0x30       # PonP: 上电选择 (48)
        self.PARAM_PROGRAM_PARAM = 0x31     # PAF: 程序参数 (49)
        self.PARAM_CURRENT_SEGMENT = 0x32   # StEP: 当前段号 (50)
        self.PARAM_RUN_STATUS = 0x1B        # Srun: 运行/停止选择 (27)
        self.PARAM_MANUAL_AUTO = 0x18       # AMAn: 手动/自动选择 (24)
        # 注意：程序段数据从 0x50 开始（SP1=0x50, t1=0x51, SP2=0x52, t2=0x53...）

    def connect(self):
        """连接串口"""
        try:
            self.ser = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,  # 协议说明中通常用1个停止位
                timeout=1
            )
            print(f"成功连接到串口 {self.port}")

            # 读取小数点位置参数 dPt (0x0C)
            self.read_dpt_parameter()
            return True
        except Exception as e:
            print(f"连接串口失败: {e}")
            return False

    def disconnect(self):
        """断开串口连接"""
        if self.ser and self.ser.is_open:
            self.ser.close()
            print("串口连接已关闭")

    def calculate_checksum(self, command, param, data_low=0, data_high=0):
        """计算16位校验码"""
        if command == 0x43:  # 写指令
            value = data_low + (data_high << 8)
            checksum_data = param * 256 + command + value + self.address
        else:  # 读指令 (0x52)
            checksum_data = param * 256 + command + self.address

        checksum = checksum_data & 0xFFFF
        return checksum & 0xFF, (checksum >> 8) & 0xFF

    def build_command(self, command, param, data_low=0, data_high=0):
        """构建指令字节流"""
        addr_byte = self.address + 0x80  # 地址代号 = 地址 + 80H
        low_c, high_c = self.calculate_checksum(command, param, data_low, data_high)

        return bytes([
            addr_byte, addr_byte,  # 两个相同的地址字节
            command,               # 指令代码 (0x52 读 / 0x43 写)
            param,                 # 参数代号
            data_low, data_high,   # 数据低字节和高字节
            low_c, high_c          # 校验码（低字节在前）
        ])

    def send_command(self, command_bytes, wait_time=0.1):
        """发送指令并接收10字节响应"""
        try:
            if not self.ser or not self.ser.is_open:
                print("串口未连接")
                return None

            self.ser.write(command_bytes)
            time.sleep(wait_time)

            response = self.ser.read(10)
            if len(response) == 10:
                return response
            else:
                print(f"响应数据不完整，收到 {len(response)} 字节")
                return None
        except Exception as e:
            print(f"发送指令失败: {e}")
            return None

    def read_dpt_parameter(self):
        """读取小数点位置参数 dPt (0x0C)"""
        command = self.build_command(0x52, 0x0C)
        response = self.send_command(command)

        if response:
            param_value = response[6] + (response[7] << 8)
            self.dpt_value = param_value
            print(f"读取到小数点位置参数 dPt: {param_value} (>=128 表示需 ÷10)")
        else:
            print("读取 dPt 失败，使用默认值 128")
            self.dpt_value = 128

    def convert_temperature_to_raw(self, temperature):
        """将温度值转换为原始整数（考虑 dPt）"""
        if self.dpt_value >= 128:
            raw_value = int(round(temperature * 10))
        else:
            dpt = self.dpt_value
            multiplier = [1, 10, 100, 1000][dpt] if dpt in (0,1,2,3) else 1
            raw_value = int(round(temperature * multiplier))

        # 转换为16位无符号表示（负数用补码）
        if raw_value < 0:
            raw_value = 65536 + raw_value
        return raw_value & 0xFFFF

    def read_parameter(self, param_code):
        """读取指定参数值（有符号16位）"""
        command = self.build_command(0x52, param_code)
        response = self.send_command(command)

        if response:
            param_value = response[6] + (response[7] << 8)
            if param_value > 32767:
                param_value -= 65536
            return param_value
        return None

    def write_parameter(self, param_code, value):
        """写入指定参数"""
        if value < 0:
            value = 65536 + value
        data_low = value & 0xFF
        data_high = (value >> 8) & 0xFF

        command = self.build_command(0x43, param_code, data_low, data_high)
        response = self.send_command(command)

        if response:
            print(f"参数 0x{param_code:02X} 写入成功: {value}")
            return True
        else:
            print(f"参数 0x{param_code:02X} 写入失败")
            return False

    def stop_program(self):
        """停止程序运行 (Srun = 1)"""
        print("停止程序运行...")
        return self.write_parameter(self.PARAM_RUN_STATUS, 1)

    def set_auto_mode(self):
        """设置为自动模式 (AMAn = 1)"""
        print("设置为自动模式...")
        return self.write_parameter(self.PARAM_MANUAL_AUTO, 1)

    def set_program_segments(self, segment_count):
        """设置程序段数 Pno (0x2F)"""
        print(f"设置程序段数为: {segment_count}")
        return self.write_parameter(self.PARAM_PROGRAM_SEGMENTS, segment_count)

    def set_power_on_behavior(self, behavior=2):
        """
        设置上电行为 PonP (0x30)
        0: Cont, 1: Stop, 2: run1 (推荐), 3: dASt, 4: Hold
        """
        behaviors = {0: "继续", 1: "停止", 2: "运行第一段", 3: "断电记忆", 4: "保持"}
        print(f"设置上电行为: {behaviors.get(behavior, '未知')}")
        return self.write_parameter(self.PARAM_ON_POWER_UP, behavior)

    def write_segment_data(self, segment_index, temperature, time_minutes):
        """
        写入程序段数据（修正：SP在前，t在后）
        
        程序段存储格式：
          - 第1段: SP1 @ 0x50, t1 @ 0x51
          - 第2段: SP2 @ 0x52, t2 @ 0x53
          - 第n段: SPn @ 0x50 + (n-1)*2, tn @ 0x51 + (n-1)*2
        """
        base_addr = 0x50
        temp_param_index = base_addr + (segment_index - 1) * 2      # 温度地址 (SPn)
        time_param_index = temp_param_index + 1                    # 时间地址 (tn)

        temp_raw = self.convert_temperature_to_raw(temperature)
        time_raw = int(time_minutes * 10)  # 时间单位：0.1 分钟

        print(f"写入第{segment_index}段: 温度={temperature}°C ({temp_raw}), 时间={time_minutes}分钟 ({time_raw})")
        print(f"  -> 温度地址: 0x{temp_param_index:02X}, 时间地址: 0x{time_param_index:02X}")

        temp_success = self.write_parameter(temp_param_index, temp_raw)
        time_success = self.write_parameter(time_param_index, time_raw)

        return temp_success and time_success

    def start_program(self):
        """启动程序运行 (Srun = 0)"""
        print("启动程序运行...")
        return self.write_parameter(self.PARAM_RUN_STATUS, 0)

    def get_program_status(self):
        """获取程序运行状态"""
        current_segment = self.read_parameter(0x2E)
        run_status = self.read_parameter(self.PARAM_RUN_STATUS)

        status_text = {0: "运行", 1: "停止", 2: "保持"}
        return {
            'current_segment': current_segment,
            'run_status': run_status,
            'status_text': status_text.get(run_status, "未知")
        }

    def create_sintering_program(self):
        """创建烧结工艺示例程序"""
        print("创建典型烧结工艺程序...")
        return [
            (1, 0, 600, "上升1°C"),
            (2, 600, 180, "下降1°C"),
            (3, 600, 217, "程序结束"),
            (4, 1250, 180, "程序结束"),
            (5, 1250, -121, "程序结束")
        ]

    def upload_program(self, program_data):
        """上传多段程序到仪表"""
        if not self.connect():
            return False

        try:
            print("开始上传多段程序...")

            # 1. 停止当前程序
            self.stop_program()
            time.sleep(0.5)

            # 2. 设置为自动模式
            self.set_auto_mode()
            time.sleep(0.5)

            # 3. 设置程序段数 (Pno = 0x2F)
            segment_count = len(program_data)
            if not self.set_program_segments(segment_count):
                print("设置程序段数失败")
                return False
            time.sleep(0.5)

            # 4. 设置上电行为为“运行第一段”（更可靠）
            self.set_power_on_behavior(2)
            time.sleep(0.5)

            # 5. 逐段上传程序数据（从 0x50 开始，SP-t顺序！）
            print("\n上传程序段数据:")
            print("段号\t温度(°C)\t时间(分钟)\t描述")
            print("-" * 60)

            success_count = 0
            for segment in program_data:
                segment_index, temperature, time_minutes, description = segment
                print(f"{segment_index}\t{temperature}\t\t{time_minutes}\t\t{description}")

                if self.write_segment_data(segment_index, temperature, time_minutes):
                    success_count += 1
                else:
                    print(f"第{segment_index}段上传失败")

                time.sleep(0.2)

            if success_count == segment_count:
                print(f"\n✅ 程序上传成功! 共{segment_count}段")
                total_time = sum(seg[2] for seg in program_data)
                max_temp = max(seg[1] for seg in program_data)
                print(f"总时长: {total_time} 分钟, 最高温度: {max_temp}°C")
                
                # 验证写入的数据
                print("\n验证写入的数据:")
                for i in range(1, segment_count + 1):
                    sp_addr = 0x50 + (i - 1) * 2
                    t_addr = sp_addr + 1
                    sp_val = self.read_parameter(sp_addr)
                    t_val = self.read_parameter(t_addr)
                    
                    divisor = 10 if self.dpt_value >= 128 else 1
                    sp_real = (sp_val / divisor) if sp_val is not None else None
                    t_real = (t_val / 10.0) if t_val is not None else None
                    
                    print(f"  第{i}段: SP@0x{sp_addr:02X}={sp_real}°C, t@0x{t_addr:02X}={t_real}分钟")
                
                return True
            else:
                print(f"\n❌ 程序上传不完全! 成功 {success_count}/{segment_count} 段")
                return False

        except Exception as e:
            print(f"程序上传过程中发生错误: {e}")
            return False
        finally:
            self.disconnect()

    def start_uploaded_program(self):
        """启动已上传的程序"""
        if not self.connect():
            return False

        try:
            status = self.get_program_status()
            print(f"当前状态: {status['status_text']}, 当前段: {status['current_segment']}")

            if self.start_program():
                print("程序启动命令已发送")
                time.sleep(1)
                status = self.get_program_status()
                print(f"启动后状态: {status['status_text']}, 当前段: {status['current_segment']}")
                
                # 验证当前 SV 是否已变为程序段设定值
                cmd = self.build_command(0x52, 0x00)
                resp = self.send_command(cmd)
                if resp:
                    sv_raw = resp[2] + (resp[3] << 8)
                    if sv_raw > 32767: sv_raw -= 65536
                    divisor = 10 if self.dpt_value >= 128 else 1
                    sv = sv_raw / divisor
                    print(f"当前 SV 值: {sv:.1f}°C")
                
                return True
            else:
                print("程序启动失败")
                return False
        finally:
            self.disconnect()

    def monitor_program_execution(self, duration=60, interval=5):
        """监控程序执行状态（读取 PV 和 SV）"""
        if not self.connect():
            return

        print(f"开始监控程序执行（{duration}秒，间隔{interval}秒）")
        print("时间\t\t当前段\t状态\tPV(°C)\tSV(°C)")
        print("-" * 50)

        start_time = time.time()
        try:
            while time.time() - start_time < duration:
                now = datetime.now().strftime("%H:%M:%S")
                status = self.get_program_status()

                # 读取 PV 和 SV（通过读任意参数，返回包含 PV/SV 的10字节）
                cmd = self.build_command(0x52, 0x00)  # 读给定值（但返回含PV/SV）
                resp = self.send_command(cmd)
                if resp:
                    pv_raw = resp[0] + (resp[1] << 8)
                    sv_raw = resp[2] + (resp[3] << 8)
                    if pv_raw > 32767: pv_raw -= 65536
                    if sv_raw > 32767: sv_raw -= 65536

                    # 根据 dPt 转换
                    divisor = 10 if self.dpt_value >= 128 else 1
                    pv = pv_raw / divisor
                    sv = sv_raw / divisor

                    print(f"{now}\t{status['current_segment']}\t{status['status_text']}\t{pv:.1f}\t{sv:.1f}")
                else:
                    print(f"{now}\t读取失败")

                time.sleep(interval)
        except KeyboardInterrupt:
            print("\n监控被中断")
        finally:
            self.disconnect()

program_1 = [
        (1, 0, 600, "上升1°C"),
        (2, 600, 180, "下降1°C"),
        (3, 600, 150, "程序结束"),
        (4, 1050, 180, "程序结束"),
        (5, 1050, -121, "程序结束")
    ]
program_2 = [
        (1, 0, 600, "上升1°C"),
        (2, 600, 180, "下降1°C"),
        (3, 600, 158, "程序结束"),
        (4, 1075, 180, "程序结束"),
        (5, 1075, -121, "程序结束")
    ]
program_3 = [
        (1, 0, 600, "上升1°C"),
        (2, 600, 180, "下降1°C"),
        (3, 600, 192, "程序结束"),
        (4, 1175, 180, "程序结束"),
        (5, 1175, -121, "程序结束")
    ]
program_4 = [
        (1, 0, 600, "上升1°C"),
        (2, 600, 180, "下降1°C"),
        (3, 600, 200, "程序结束"),
        (4, 1200, 120, "程序结束"),
        (5, 1200, -121, "程序结束")
    ]
program_5 = [
        (1, 0, 600, "上升1°C"),
        (2, 600, 180, "下降1°C"),
        (3, 600, 200, "程序结束"),
        (4, 1200, 180, "程序结束"),
        (5, 1200, -121, "程序结束")
    ]
program_6 = [
        (1, 0, 600, "上升1°C"),
        (2, 600, 180, "下降1°C"),
        (3, 600, 167, "程序结束"),
        (4, 1100, 120, "程序结束"),
        (5, 1100, -121, "程序结束")
    ]
program_7 = [
        (1, 0, 600, "上升1°C"),
        (2, 600, 180, "下降1°C"),
        (3, 600, 167, "程序结束"),
        (4, 1100, 180, "程序结束"),
        (5, 1100, -121, "程序结束")
    ]

# 使用示例
def main():
    writer = AIBUSProgramWriter(
        port='COM3',
        baudrate=9600,
        address=3
    )

    print("=== 上传烧结程序 ===")
    program = program_7
    if writer.upload_program(program):
        print("✅ 程序上传成功！")
        if input("是否启动程序? (y/n): ").lower() == 'y':
            writer.start_uploaded_program()
            if input("是否监控执行? (y/n): ").lower() == 'y':
                writer.monitor_program_execution(duration=120)
    else:
        print("❌ 程序上传失败！")

    print("\n" + "=" * 50)

    # 示例2: 上传退火工艺程序
    # print("=== 示例2: 上传退火工艺程序 ===")
    # annealing_program = writer.create_annealing_program()
    #
    # if writer.upload_program(annealing_program):
    #     print("退火程序上传成功!")
    # else:
    #     print("退火程序上传失败!")

if __name__ == "__main__":
    main()



