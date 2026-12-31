"""
PDF names, such as `T` and `Kids`, as PDF writes them.

Each constant is named after the PDF key or name it holds, in the same case,
so `CA` and `ca` are different entries. `KEY_I` holds `/I`, since Ruff rejects
`I` as an ambiguous name.
"""

Title = "/Title"  # pylint: disable=invalid-name
Root = "/Root"  # pylint: disable=invalid-name
Encrypt = "/Encrypt"  # pylint: disable=invalid-name
EncryptMetadata = "/EncryptMetadata"  # pylint: disable=invalid-name
ID = "/ID"
ByteRange = "/ByteRange"  # pylint: disable=invalid-name
Metadata = "/Metadata"  # pylint: disable=invalid-name
XML = "/XML"
Annots = "/Annots"  # pylint: disable=invalid-name
Annot = "/Annot"  # pylint: disable=invalid-name
P = "/P"
B = "/B"
Link = "/Link"  # pylint: disable=invalid-name
Dest = "/Dest"  # pylint: disable=invalid-name
Dests = "/Dests"  # pylint: disable=invalid-name
Names = "/Names"  # pylint: disable=invalid-name
Contents = "/Contents"  # pylint: disable=invalid-name
Widget = "/Widget"  # pylint: disable=invalid-name
XObject = "/XObject"  # pylint: disable=invalid-name
Form = "/Form"  # pylint: disable=invalid-name
BBox = "/BBox"  # pylint: disable=invalid-name
Matrix = "/Matrix"  # pylint: disable=invalid-name
T = "/T"
TU = "/TU"
Rect = "/Rect"  # pylint: disable=invalid-name
FT = "/FT"
Parent = "/Parent"  # pylint: disable=invalid-name
Kids = "/Kids"  # pylint: disable=invalid-name
Ff = "/Ff"  # pylint: disable=invalid-name
F = "/F"
Tx = "/Tx"  # pylint: disable=invalid-name
V = "/V"
AP = "/AP"
KEY_I = "/I"
N = "/N"
R = "/R"
Sig = "/Sig"  # pylint: disable=invalid-name
DA = "/DA"
DR = "/DR"
DV = "/DV"
Btn = "/Btn"  # pylint: disable=invalid-name
MaxLen = "/MaxLen"  # pylint: disable=invalid-name
Q = "/Q"
Ch = "/Ch"  # pylint: disable=invalid-name
Opt = "/Opt"  # pylint: disable=invalid-name
AS = "/AS"
Yes = "/Yes"  # pylint: disable=invalid-name
Off = "/Off"  # pylint: disable=invalid-name
MK = "/MK"
BC = "/BC"
BS = "/BS"
W = "/W"
H = "/H"
TP = "/TP"
IF = "/IF"
# a widget's background color, in its appearance characteristics (/MK)
BG = "/BG"
# how a pushbutton's icon fits (/IF): when it scales, how, and whether it
# fits the full bounds of the widget
SW = "/SW"
FB = "/FB"

# javascript
A = "/A"
AA = "/AA"
# field actions in /AA that format a value or check keystrokes, with F
K = "/K"
Action = "/Action"  # pylint: disable=invalid-name
S = "/S"
GoTo = "/GoTo"  # pylint: disable=invalid-name
ResetForm = "/ResetForm"  # pylint: disable=invalid-name
SubmitForm = "/SubmitForm"  # pylint: disable=invalid-name
Hide = "/Hide"  # pylint: disable=invalid-name
Next = "/Next"  # pylint: disable=invalid-name
Flags = "/Flags"  # pylint: disable=invalid-name
JavaScript = "/JavaScript"  # pylint: disable=invalid-name
JS = "/JS"
OpenAction = "/OpenAction"  # pylint: disable=invalid-name
# navigation node forward and backward actions
NA = "/NA"
PA = "/PA"
E = "/E"
X = "/X"
D = "/D"
U = "/U"
Fo = "/Fo"  # pylint: disable=invalid-name
Bl = "/Bl"  # pylint: disable=invalid-name

# Font dict
Length = "/Length"  # pylint: disable=invalid-name
Length1 = "/Length1"  # pylint: disable=invalid-name
Type = "/Type"  # pylint: disable=invalid-name
FontDescriptor = "/FontDescriptor"  # pylint: disable=invalid-name
FontName = "/FontName"  # pylint: disable=invalid-name
FontFile2 = "/FontFile2"  # pylint: disable=invalid-name
Font = "/Font"  # pylint: disable=invalid-name
Subtype = "/Subtype"  # pylint: disable=invalid-name
TrueType = "/TrueType"  # pylint: disable=invalid-name
BaseFont = "/BaseFont"  # pylint: disable=invalid-name
Filter = "/Filter"  # pylint: disable=invalid-name
DecodeParms = "/DecodeParms"  # pylint: disable=invalid-name
FlateDecode = "/FlateDecode"  # pylint: disable=invalid-name
Encoding = "/Encoding"  # pylint: disable=invalid-name
WinAnsiEncoding = "/WinAnsiEncoding"  # pylint: disable=invalid-name
MacRomanEncoding = "/MacRomanEncoding"  # pylint: disable=invalid-name
Widths = "/Widths"  # pylint: disable=invalid-name
FirstChar = "/FirstChar"  # pylint: disable=invalid-name
LastChar = "/LastChar"  # pylint: disable=invalid-name
MissingWidth = "/MissingWidth"  # pylint: disable=invalid-name

Resources = "/Resources"  # pylint: disable=invalid-name

# resources that content streams name, other than fonts and XObjects, and the
# entries that lead to more content streams
ExtGState = "/ExtGState"  # pylint: disable=invalid-name
ColorSpace = "/ColorSpace"  # pylint: disable=invalid-name
Pattern = "/Pattern"  # pylint: disable=invalid-name
Shading = "/Shading"  # pylint: disable=invalid-name
Properties = "/Properties"  # pylint: disable=invalid-name
G = "/G"
RI = "/RI"
IX = "/IX"

# For Adobe Acrobat
AcroForm = "/AcroForm"  # pylint: disable=invalid-name
Fields = "/Fields"  # pylint: disable=invalid-name
CO = "/CO"
XFA = "/XFA"
NeedAppearances = "/NeedAppearances"  # pylint: disable=invalid-name

# entries read when choosing a PDF version
Info = "/Info"  # pylint: disable=invalid-name
Version = "/Version"  # pylint: disable=invalid-name
Extensions = "/Extensions"  # pylint: disable=invalid-name
BaseVersion = "/BaseVersion"  # pylint: disable=invalid-name
ExtensionLevel = "/ExtensionLevel"  # pylint: disable=invalid-name
ToUnicode = "/ToUnicode"  # pylint: disable=invalid-name
SMask = "/SMask"  # pylint: disable=invalid-name
URI = "/URI"
CA = "/CA"
ca = "/ca"  # pylint: disable=invalid-name

# signature dictionaries, signature fields and the form's signature flags
SigFlags = "/SigFlags"  # pylint: disable=invalid-name
SubFilter = "/SubFilter"  # pylint: disable=invalid-name
Adobe_PPKLite = "/Adobe.PPKLite"  # pylint: disable=invalid-name
adbe_pkcs7_detached = "/adbe.pkcs7.detached"  # pylint: disable=invalid-name
DocTimeStamp = "/DocTimeStamp"  # pylint: disable=invalid-name
M = "/M"
Name = "/Name"  # pylint: disable=invalid-name
Lock = "/Lock"  # pylint: disable=invalid-name
SV = "/SV"
Perms = "/Perms"  # pylint: disable=invalid-name
# optional content, which can hide an annotation
OC = "/OC"
# the page boundaries that a viewer shows
MediaBox = "/MediaBox"  # pylint: disable=invalid-name
CropBox = "/CropBox"  # pylint: disable=invalid-name
# the standard font that a signature's appearance writes its text in
Type1 = "/Type1"  # pylint: disable=invalid-name
Helvetica = "/Helvetica"  # pylint: disable=invalid-name
# trailer entries that an incremental update doesn't copy from the trailer before it
Prev = "/Prev"  # pylint: disable=invalid-name
Size = "/Size"  # pylint: disable=invalid-name
XRefStm = "/XRefStm"  # pylint: disable=invalid-name
