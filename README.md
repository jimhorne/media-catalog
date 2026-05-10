# Media Library Workflows
A set of workflows and scripts to help organise my SnakFlix media library

## Installing env
```bash
conda env create -p ./venv -f env.yml
conda activate ./venv
pip install -e .
```
For Windows cross-platform compatibility will need to install env in WSL too for ext4 drives. Assuming repo is cloned into Windows:

```bash
conda env create -p ~/media-catalog-venv -f /mnt/<windows drive repo location>/env.yml
conda activate ~/media-catalog-venv
pip install -e /mnt/<windows drive repo location>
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


## Mounting Ext4 SATA on WSL
Open PowerShell and type the following:

	Get-WmiObject Win32_DiskDrive | Select-Object DeviceID, Model, Size

Find the DeviceID of your drive (e.g. \\.\PHYSICALDRIVE1)
Still in PowerShell type the following (changing DeviceID as appropriate):

	wsl --mount \\.\PHYSICALDRIVE1 --bare


Open an Ubuntu (or whatever) terminal for WSL2 and type

	lsblk -f

Check your drive is now listed and note the 'dev' point (e.g. sda/sdb/sdc/sdd etc.)
Check its details and filesystem using the following command:

	sudo blkid

Mount the drive using the following command (you must use mkdir first to create the mount point if it doesn't already exist). Do double check the /dev/sdX location as it will not always be sdd, WSL2 may remount drives on boot in a somewhat random order.

	sudo mount /dev/sdd /mnt/M2SATA

Check it mounted successfully using 'lsblk' and also by navigating to the directory

To only transfer new files to the destination folders use the following command:

	rsync -av --ignore-existing --progress /mnt/e/zMovies/\!Documentary/* /mnt/M2SATA/Movies/\!Documentary/

The --ignore-existing flag instructs rsync to skip copying files that already exist in the destination directory. Can replace --ignore-existing with --update if you just want to ensure that only newer files from the source are copied to the destination (including overwriting existing but older duplicate files).

When you are done, unmount with the following command:

	sudo umount /mnt/M2SATA

Then in PowerShell

  wsl --unmount \\.\PHYSICALDRIVE1

Try to eject drive also using Windows "Safely Remove Media" in the Taskbar, although this may not be possible. As long as nothing else using it, you should be able to just unplug (Windows can't really use it as Filesystem is wrong).


## Checking Kodi database

sqlite3 is first installed on the pi using:


	sudo apt-get install libsqlite3-dev sqlite3

Then navigate to the Kodi databse, found in "~/.kodi/userdata/Database"
Open SQLite3 on the database:

	sqlite3 ./MyVideos116.db

Movie paths:
  files.strFilename       filename
  movie.c22               dir path
  path.strPath            dir path

TV Show paths:
  files.strFilename       filename
  episode.c18             full path
  path.strPath            dir path (path for show parent dir; paths for season dirs)

Notes on tables:
  path
    - idPath
    - strHash
  movie
    - idFile
  file
    - idFile
    - idPath
  episode
    - idFile

Paths are stored in the c22 column in the movie table and c22 and strPath columns in the movie_view table; or the strPath column in the tvshow_view table. Filenames are stored in the strFilename column in the files table for both movies and tv shows. Movies also store filename in the movie_view table in the strFileName table. Note that the _view tables should automatically update from the tables they are linked to.

Then to edit a movie filename (note fileNAME not full path):

  UPDATE files SET strFilename = 'my new filename' WHERE idFile = 2389;
  UPDATE files SET strFilename = 'Fantastic.Beasts.The.Secrets.of.Dumbledore.2022.1080p.HMAX.WEB-DL.DDP5.1.Atmos.H.264-SMURF.mkv' WHERE idFile = 2395;

Check it with:

  SELECT idFile, strFilename FROM files WHERE idFile = 2389; 
  SELECT idFile, strFilename FROM movie_view WHERE idFile = 2389;

To edit a movie dir (note the trailing slash) and check after:

  UPDATE movie SET c22 = '/media/usb0/Movies/!Documentary/Bus 174 [2002] (118mins)/' WHERE idMovie = 2892; 
  UPDATE path SET strPath = '/media/usb0/Movies/!Documentary/Bus 174 [2002] (118mins)/' WHERE idPath = 1235; 

  SELECT idMovie, c22 FROM movie WHERE idMovie = 2892; 
  SELECT idPath, strPath FROM path WHERE idPath = 1235; 
  SELECT idMovie, c22, strPath FROM movie_view WHERE idMovie = 2892;

Then quit:

  .quit


## Mount drive to consistent location on Raspberry Pi
find the UUID of your USB drive:

	lsblk -o NAME,FSTYPE,UUID,MOUNTPOINT,SIZE,MODEL

if you don't already have one in mind, create a directory where you want the drive to be consistently mounted:

	sudo mkdir /media/usb0

test mount the drive manually first

  sudo mount UUID=<your-uuid> /media/usb0
  df -h
  ls /media/usb0

now you can edit the fstab file to add an entry for it

	sudo nano /etc/fstab

add a line like below at the bottom of the file. Tghen save the changes and exit (Ctrl + X, then press 'Y')

	UUID=8E82A007829FF247   /media/usb0   auto   defaults   0   0

for ntfs and to allow booting even if drive not attached

  UUID=B8B06C0BB06BCE86 /media/usb0 ntfs-3g defaults,nofail,noatime,x-systemd.automount,x-systemd.device-timeout=10,uid=1000,gid=1000 0 0

to apply immediately without rebooting you can remount the filesystems in the /etc/fstab file using:

	sudo mount -a