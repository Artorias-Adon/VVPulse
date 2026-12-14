#define Stage "..\..\dist\windows"
#define PreviewVersion "2.0.0.dev2"

[Setup]
AppId=VVPulse.Studio.Preview
AppName=VVPulse Studio Preview
AppVersion={#PreviewVersion}
AppPublisher=VVPulse
AppPublisherURL=https://github.com/Artorias-Adon/VVPulse
AppSupportURL=https://github.com/Artorias-Adon/VVPulse/issues
SetupIconFile={#Stage}\VVPulse.ico
DefaultDirName={localappdata}\Programs\VVPulse Preview
DisableDirPage=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
OutputDir={#Stage}\installer
OutputBaseFilename=VVPulse-{#PreviewVersion}-win-x64-setup
Compression=lzma2
SolidCompression=yes
UninstallDisplayIcon={app}\VVPulse.exe
LicenseFile={#Stage}\VVPulse\licenses\VVPulse.txt
DisableProgramGroupPage=yes
UsePreviousSetupType=yes

[Messages]
SetupWindowTitle=安装 %1
ButtonBack=< 上一步(&B)
ButtonNext=下一步(&N) >
ButtonInstall=安装(&I)
ButtonCancel=取消
ButtonFinish=完成(&F)
ButtonWizardBrowse=浏览(&R)…
WizardLicense=许可协议
LicenseLabel=请阅读以下许可协议。
LicenseLabel3=安装 VVPulse 前请阅读许可协议。接受协议后可以继续安装。
LicenseAccepted=我接受协议(&A)
LicenseNotAccepted=我不接受协议(&D)
WizardSelectDir=选择安装位置
SelectDirDesc=将 [name] 安装到哪个文件夹？
SelectDirLabel3=安装程序会将 [name] 安装到以下文件夹。
SelectDirBrowseLabel=仅为当前用户安装。点击“下一步”继续，或点击“浏览”选择其他位置。
WizardSelectComponents=选择组件
SelectComponentsDesc=选择要安装的插件
SelectComponentsLabel2=默认仅安装工作台。请勾选需要的插件，也可以稍后在插件中心添加同一次构建的离线插件包。
ComponentsDiskSpaceMBLabel=选中的组件至少需要 [mb] MB 可用磁盘空间。
WizardReady=准备安装
ReadyLabel1=安装程序已准备好在此电脑上安装 [name]。
ReadyLabel2a=点击“安装”开始离线安装，或点击“上一步”更改选项。
ReadyLabel2b=点击“安装”开始离线安装。
ReadyMemoDir=安装位置
ReadyMemoType=安装类型
ReadyMemoComponents=选中的组件
WizardInstalling=正在安装
InstallingLabel=正在安装 [name]，请稍候。
FinishedHeadingLabel=[name] 安装完成
FinishedLabelNoIcons=[name] 已安装。点击“完成”退出安装程序。
FinishedLabel=[name] 已安装。点击“完成”退出，再从开始菜单打开工作台。

[Types]
Name: "studio"; Description: "仅安装工作台"
Name: "full"; Description: "工作台和全部插件"
Name: "custom"; Description: "自定义安装"; Flags: iscustom

[Components]
Name: "studio"; Description: "VVPulse 工作台（必选）"; Types: studio full custom; Flags: fixed
Name: "teaching"; Description: "教学实验台与合成数据（Teaching）"; Types: full
Name: "simulation"; Description: "电路绘制、闭环仿真与实测对照（Simulation）"; Types: full
Name: "designer"; Description: "可视化工程组态（Designer）"; Types: full
Name: "bridge"; Description: "只读获取本机 VVPhmi 快照（Bridge）"; Types: full
Name: "recordings"; Description: "离线录制数据回放（Recordings）"; Types: full
Name: "logic"; Description: "逻辑编程与离散控制图（Logic）"; Types: full

[InstallDelete]
; Previous wheel metadata must go even when a component remains selected.
#include "..\..\dist\windows\upgrade-components.iss"
; Remove only files listed in this installer when a component is deselected.
#include "..\..\dist\windows\remove-components.iss"

[UninstallDelete]
; Offline components can be added after setup. Only remove exact files from
; this build, regardless of setup-time selections. Keep nonempty directories.
#include "..\..\dist\windows\uninstall-components.iss"
Type: dirifempty; Name: "{app}\user-plugins"

[Files]
Source: "{#Stage}\VVPulse\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs
Source: "{#Stage}\components\teaching\*"; DestDir: "{app}\user-plugins"; Components: teaching; Flags: ignoreversion recursesubdirs
Source: "{#Stage}\components\simulation\*"; DestDir: "{app}\user-plugins"; Components: simulation; Flags: ignoreversion recursesubdirs
Source: "{#Stage}\components\recordings\*"; DestDir: "{app}\user-plugins"; Components: recordings; Flags: ignoreversion recursesubdirs
Source: "{#Stage}\components\logic\*"; DestDir: "{app}\user-plugins"; Components: logic; Flags: ignoreversion recursesubdirs
Source: "{#Stage}\components\designer\*"; DestDir: "{app}\user-plugins"; Components: designer; Flags: ignoreversion recursesubdirs
Source: "{#Stage}\components\bridge\*"; DestDir: "{app}\user-plugins"; Components: bridge; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{userprograms}\VVPulse Studio Preview"; Filename: "{app}\VVPulse.exe"; WorkingDir: "{app}"
