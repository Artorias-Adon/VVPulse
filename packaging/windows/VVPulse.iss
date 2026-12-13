#define Stage "..\..\dist\windows"
#define PreviewVersion "2.0.0.dev1"

[Setup]
AppId=VVPulse.Studio.Preview
AppName=VVPulse Studio Preview
AppVersion={#PreviewVersion}
AppPublisher=VVPulse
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

[Types]
Name: "studio"; Description: "Studio only"
Name: "full"; Description: "Studio with all optional plugins"
Name: "custom"; Description: "Custom installation"; Flags: iscustom

[Components]
Name: "studio"; Description: "VVPulse Studio"; Types: studio full custom; Flags: fixed
Name: "teaching"; Description: "Teaching - synthetic signal bench"; Types: full
Name: "simulation"; Description: "Simulation - RC and circuit analysis"; Types: full
Name: "designer"; Description: "Designer - visual project editor"; Types: full
Name: "bridge"; Description: "Bridge - local read-only VVPhmi snapshots"; Types: full
Name: "recordings"; Description: "Recordings - offline signal viewer"; Types: full
Name: "logic"; Description: "Logic - dataflow compiler"; Types: full

[InstallDelete]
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
