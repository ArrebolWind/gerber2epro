# gerber2epro

把 Gerber 压缩包按比例缩小，转成嘉立创EDA专业版工程（.epro2）。导入嘉立创EDA后在 EDA 里下单，就能用 EDA 下单的免费打样。

最初是给 2026 嵌赛 FPGA 赛道的 PCB 荣誉证书写的：证书原尺寸 148×210mm，缩到 70×99mm，进入 10×10cm 的免费打样范围。

## 用法

1. 安装 Python 3.8 以上版本，安装时勾选 Add Python to PATH
2. 下载本仓库（Code → Download ZIP）并解压
3. 把 Gerber 压缩包拖到 `拖到这里运行.bat` 上，第一次运行会自动安装 shapely 和 pillow
4. 压缩包旁边会生成 `xxx_70x99mm.epro2` 和一张预览图
5. 打开嘉立创EDA专业版，文件 → 导入 → 嘉立创EDA专业版，选这个 epro2，打开 PCB1 后点「PCB下单」

也可以用命令行：

```
pip install -r requirements.txt
python gerber2epro.py SOC-xxxxxxxx.zip              # 最长边缩到 99mm
python gerber2epro.py SOC-xxxxxxxx.zip --size 95    # 最长边缩到 95mm
python gerber2epro.py SOC-xxxxxxxx.zip --scale 0.5  # 指定缩放倍数
python gerber2epro.py SOC-xxxxxxxx.zip --raw        # 证书也不做背面处理
```

## 嵌赛证书的背面处理

嘉立创免费沉金要求沉金面积不超过 20 平方厘米，证书原样缩小后大约 29。识别到 148×210mm 的证书时，脚本会自动：

- 保留背面中间广告的沉金，"安路科技"四个字削细 0.1mm
- 把背面四周的边框、两个二维码、底部横幅改成白色丝印
- 正面不动

处理后沉金面积大约 18.5 平方厘米，运行结束时会打印出来。下单时表面处理选沉金，丝印选白色。

## 说明

- 只处理顶/底层铜、阻焊、丝印和板框，钻孔和内层会被忽略
- 图形全部转成无网络的填充，适合证书、logo 这类工艺品板
- 缩小后少量细线不到 0.1mm，接近工艺极限；背面二维码转成丝印后基本扫不出来
- `pcb_template.txt` 是嘉立创EDA新建 PCB 的默认图层和规则设置，缺了也能运行
- 在嘉立创EDA专业版 4.1.97 上测试过

## License

MIT
