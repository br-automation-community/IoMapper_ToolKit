# IoMapper_ToolKit

Generate I/O arrays and map them to hardware channels in B&R Automation Studio projects, from a plain-text configuration file.

IoMapper_ToolKit reads the project's hardware configuration, finds every digital and analog I/O channel, declares the variable arrays (sized to the hardware) and writes the I/O mapping, in physical module order. You only say what the arrays should be called. Run it again after adding modules and it continues the numbering and resizes the arrays.

Python standard library only. No installation.

> **Status:** tested on Automation Studio **4.12 & 6** projects. IoMapper_ToolKit refuses to edit a hardware file whose layout it does not understand, rather than writing a bad file.

---

## 1. Requirements

- Python 3.8 or newer.
- The project must have been **built once** in Automation Studio. The build writes the channel list of every module (`Temp\Objects\<config>\<cpu>\ChannelConfiguration.xml`). Without it IoMapper_ToolKit does not know the channel names and stops with a message listing the affected modules. The project builds fine with no program code.
- Close Automation Studio while IoMapper_ToolKit runs.

## 2. Setup

1. Put `IoMapper.py` and `spec.txt` in a folder inside the project, for example `Logical\AutoMapper`. The tool finds the project by looking upward for the `.apj` file.
2. Optional: add both files to a package in Automation Studio so they travel with the project.
3. Edit `spec.txt` (section 4).

The file may be renamed freely. The banner shows whatever name it has.

## 3. Running it

| What you want | How |
|---|---|
| Normal run | double-click `IoMapper.py`, or `python IoMapper.py` |
| Preview only, nothing is written | `python IoMapper.py run --dry` |
| Use another spec file | `python IoMapper.py run my_spec.txt` |
| Run without the final "Press Enter" pause | add `--no-pause` |

By default IoMapper_ToolKit writes straight into the project. Before overwriting any file it copies the old version to `_IoMapper_backup\<date_time>` inside the project. At the end it waits for Enter so you can read the summary.

After a run, open the project in Automation Studio and build it.

Typical workflow after adding modules:

1. Add the modules in Automation Studio and **build**.
2. Run IoMapper_ToolKit.

## 4. The configuration file (`spec.txt`)

A line is `key = value`, a `[section]` heading, or a comment starting with `#`. Comments may also follow a value (`mode = append   # note`). Lines above the first heading count as `[project]`.

### Example

```
[project]
mode  = append
order = chain

[arrays]
DI = gDi
DO = gDo
AI = gAi
AO = gAo
```

### `[project]`

| Key | Values | Meaning |
|---|---|---|
| `mode` | `append` (default), `fill`, `rebuild` | See below. |
| `order` | `chain` (default), `name` | `chain`: physical order along the X2X bus, stations ordered by POWERLINK node number. `name`: alphabetical by module name. |
| `path` | folder | Project root. Leave out when the tool sits inside the project. |
| `config`, `cpu` | names | Only needed if `Physical` holds several configurations or CPUs. |
| `output` | `inplace` or a folder | Default is `inplace` when the tool sits in the project, otherwise `brio_out`. A folder name writes there (mirroring project paths) and leaves the project untouched. |
| `report` | file name | Also write a CSV list of every mapping (variable, direction, module, channel, class). |
| `catalog` | file | Extra module catalogue (made with `learn`). Repeatable. |
| `tags` | file | CSV `module,channel,variableName` for channels that should get a real name instead of an array element. |

**`mode`**

- `append`: maps only modules that have no mappings yet. Existing mappings are never touched or renumbered. Use this on a live project.
- `fill`: also maps the unmapped channels of partly mapped modules.
- `rebuild`: discards all existing mappings of DI/DO/AI/AO channels and numbers everything again from the first index. Anything using the old index numbers will point at a different channel afterwards. Use only on a fresh project.

### `[arrays]`

One array per class. Each channel becomes an element: `Name[0]`, `Name[1]`, and so on.

```
[arrays]
DI = gDi        # digital inputs
DO = gDo        # digital outputs
AI = gAi        # analog inputs
AO = gAo        # analog outputs
```

IoMapper_ToolKit declares the arrays in `Logical\IoVars.var` (registered in `Logical\Package.pkg`) with the exact size the hardware needs, for example `gDi : ARRAY[0..111] OF BOOL;`. The element type comes from the module's channels (`INT`, `DINT`, `BOOL`, ...). The file starts with a fixed header comment. IoMapper_ToolKit recognises its own file by that header and regenerates it on every run, so do not put that header in files you write by hand.

If a class has no modules, nothing is declared for it.

### Optional sections

```
[class DI]              # tune a class
start    = 1            # first index (default 0)
variable = gDi          # same as the [arrays] line
constant = K_MAX_DI     # size constant to use or update (see [declarations])

[class TEMP]            # define your own class (see "Your own arrays" below)
match    = ^Temperature\d+$     # regular expression on the channel name
variable = gTemp

[add]                   # add modules to Hardware.hw (Make sure you added atleast one in the physical view and built the project)
type  = X20DI9371
total = 8               # make sure 8 exist (if there is already 8 then it will not any more)
count = 2               # this adds tow more module (use either this or the total)
after = X20DI9371b      # optional: insert after this module; default is the end of the bus
param = Supervision=off # optional module parameter, repeatable

[skip]                  # channels that are never mapped (globs allowed)
module  = X20DO9322
channel = DigitalOutput12

[map]                   # send particular modules to another array
modules  = X20CM8281    # module name or type, globs allowed
class    = DI           # optional: only this class (DI, DO, AI or AO);
variable = gDiSpare

[declarations]
emit             = constants,arrays   # what to declare: constants, arrays, tags
size             = auto               # auto | literal | constant
update_constants = yes
file             = Logical/IoVars.var
```

### Your own arrays: `[class NAME]`

IoMapper_ToolKit has four built-in classes. It sorts a channel into one of them by the channel's name:

| Class | Channel names it picks up |
|---|---|
| DI | `DigitalInput01`, `DigitalInput02`, ... |
| DO | `DigitalOutput01`, `DigitalOutput02`, ... |
| AI | `AnalogInput01`, `AnalogInput02`, ... |
| AO | `AnalogOutput01`, `AnalogOutput02`, ... |

**A channel with any other name is not mapped at all.** Examples are `OutputEnable01` on an analog output module, `Temperature01`, `Counter01` or `StatusDigitalOutput01`. To map them, define a class of your own. A class is a rule: "channels with this name go into this array".

```
[class STS_ENABLE]
match    = ^OutputEnable\d+$
variable = gStsEnable
```

| Line | Meaning |
|---|---|
| `[class STS_ENABLE]` | The name of the class. Choose anything. It is only a label and appears in the summary table. |
| `match` | A regular expression that is tested against the **channel name** (not the module name). Every channel whose name matches goes into this class. |
| `variable` | The array that receives them: `gStsEnable[0]`, `gStsEnable[1]`, and so on. The array is declared for you with the right size and data type. |
| `direction` | Optional. `IN` or `OUT`. Use it if the same channel name exists as both an input and an output. |
| `start` | Optional. First array index (default 0). |

**Writing the `match` line.** Take the channel name exactly as Automation Studio shows it, in the module's I/O mapping editor under *Channel Name*, and replace the number by `\d+`:

| Channel names | `match` |
|---|---|
| `OutputEnable01` ... `OutputEnable08` | `^OutputEnable\d+$` |
| `Temperature01`, `Temperature02` | `^Temperature\d+$` |
| `StatusDigitalOutput01` ... | `^StatusDigitalOutput\d+$` |
| `Counter01`, `Counter02` | `^Counter\d+$` |

`^` means the name starts here, `\d+` means one or more digits, `$` means the name ends here. Spelling and capital letters must match exactly.

**Step by step**

1. Find the exact channel name in the module's I/O mapping editor.
2. Add the `[class ...]` section to `spec.txt`.
3. If the modules that own these channels are **already mapped** (for example an analog output module whose `AnalogOutput` channels already have `gAo` elements), set `mode = fill` in `[project]`. In `append` mode a module that has any mapping is skipped completely, so its new channels would never be looked at. `fill` maps only the unmapped channels. It does not change or renumber existing mappings. Set `mode` back to `append` afterwards.
4. Build the project once if you added modules or changed hardware since the last build, then run IoMapper_ToolKit and build again.

**What you get.** For an `X90AO410.08-00` module:

```
::gStsEnable[0] AT %QX."X90AO410.08-00".OutputEnable01;
...
::gStsEnable[7] AT %QX."X90AO410.08-00".OutputEnable08;
```

and in `IoVars.var`:

```
gStsEnable : ARRAY[0..7] OF BOOL;
```

The `%I` or `%Q` and the data type come from the channel itself (`OutputEnable` is an output, so `%QX`).

**Good to know**

- One array holds one data type. Do not put `BOOL` and `INT` channels in the same class. Use one class per kind of channel.
- The built-in classes are checked first. A channel that matches `DI`, `DO`, `AI` or `AO` stays there, whatever your own class says.
- In the summary table, your class appears as a row. **0 mapped** means no channel name matched, or the module was skipped because of the mode (step 3).
- To send a whole class to another array for one particular module only, use `[map]` instead.

`[declarations] size`:

- `auto` (default): numeric sizes (`ARRAY[0..111]`). If the project already declares the array with a size constant, that constant is kept and updated instead.
- `literal`: always numeric.
- `constant`: always `ARRAY[0..K_MAX_<class>]` and a generated constant.

`[add]` needs the module type to be in the project already or in a catalogue file. IoMapper_ToolKit cannot invent versions or accessories for a type it has never seen.

## 5. What it does, step by step

1. Finds the project, configuration and CPU.
2. Reads `Hardware.hw` and the channel lists from the last build.
3. Lists the I/O modules in physical order: along each station's X2X bus, stations ordered by POWERLINK node number. The order it used is printed as `module order used (chain): ...`.
4. Classifies each channel (`DigitalInput01` is DI, `AnalogOutput02` is AO, and so on) and gives it the next free element of the matching array.
5. Writes `IoMap.iom` (the mappings) and `IoVars.var` (the arrays).

Example mapping lines:

```
::gAi[0] AT %ID."X20AI1744".AnalogInput01;
::gAo[1] AT %QW."X20AO2437".AnalogOutput02;
```

Lines in `IoMap.iom` that IoMapper_ToolKit does not recognise (for example a Modbus mapping `%IO...`) are kept untouched.

## 6. Other commands

| Command | Purpose |
|---|---|
| `IoMapper.py init spec.txt` | write a fully commented sample spec |
| `IoMapper.py auto <project> [--apply]` | no spec needed: infer array names and sizes from what the project already uses |
| `IoMapper.py learn <project> --out catalog.txt` | save module types and channels from a built project, for use as a `catalog` elsewhere |
| `IoMapper.py compare <projectA> <projectB>` | list the files that differ between two project copies |

## 7. Troubleshooting

| Message | Cause and fix |
|---|---|
| `NO CHANNEL LIST for: ...` | The project was never built, or the module type is new. Build once and run again, or provide a catalogue with `catalog =`. |
| `spec line N not understood` | A line is not `key = value`, a `[heading]` or a comment. Fix that line. |
| `class X mixes data types` | One class has modules whose channels have different types (for example `INT` and `DINT`). One array cannot hold both. Move the odd modules to their own array with a `[map]` section. |
| `needs index N but ... is declared 0..M` | An array you declared yourself is too small. Enlarge it. |
| `K_... does not fit in USINT` | A size constant would exceed its data type. Change the constant's type. |
| My `[class ...]` maps 0 channels | The `match` does not fit the channel name exactly (spelling, capitals, prefix), or the module already has mappings and `mode = append` skips it. Check the name in the I/O mapping editor and set `mode = fill`. |
| `choose configuration/cpu in the spec` | Several configurations exist. Set `config` and `cpu` in `[project]`. |
| `Hardware.hw layout not understood` | The file does not look like the AS 4.12 format. IoMapper_ToolKit stops without changing anything. |

## 8. Limits

- Verified on Automation Studio 4.12 & 6.7 only.
- Modules with connector parameters (serial, POWERLINK) cannot be added through `[add]`.
- Mid-bus module insertion does not update the module positions in `Hardware.hwl`.
- Always check the result by building the project in Automation Studio.