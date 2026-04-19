# Media Library Workflows
A set of workflows and scripts to help organise my SnakFlix media library

## Installing env
```bash
conda env create -p ./venv -f env.yml
conda activate ./venv
pip install -e .
```

## Onboarding new HDDs
When acquiring new HDDs they need to be first checked to ensure they meet proper requirements:
- Visual inspection
  - Did external box have any damage
  - Was HDD properly packaged inside box
  - Is manufacturer's box damaged in any way
  - (for enterprise drives) did the HDD arrive in proper anti-static container
  - Is there any sign this box has been opened before or resealed (i.e. a return swap-out)
  - Is the HDD properly packed within manufacturers box
  - Are any plastic films still attached (if not indicates not new)
  - Any evidence of previous use (scratches on casing, partially peeled film, scratching on jacks or cabling)
  - Check drive serial numbers match that of expected drive
- First boot up
  - Do you hear normal sounds (smooth spin & soft clicking during initialisation)
    - Bad sounds include loud clicking, grinding, or failure to spin
- Software tests
  - Run CrystalDiskInfo
    - SATA: Health status, power-on count, power-on hours, reallocated sectors, pending sectors, temperature, model string
    - NVMe: Health status, power-on count, power-on hours, percentage used, media and data integrity errors, unsafe shutdowns, number of error information log entries, available spare (a bit like reallocated sectors)


## Design plan
- Script that walks over HDD and collects all files and dir structure