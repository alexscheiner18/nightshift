#!/bin/sh
# Case "usbimg": 64 MB USB stick image, MBR + FAT32 partition. A text file with a recovery passphrase was
# deleted (content still in unallocated clusters); a photo carries EXIF camera + GPS tags.
set -eu
OUT=$1
W=$(mktemp -d)
truncate -s 64M $W/usb.img
printf "label: dos\nstart=2048, type=c\n" | sfdisk -q $W/usb.img
mkfs.vfat -F 32 -n KINGSTON --offset 2048 $W/usb.img 129024 >/dev/null
I="$W/usb.img@@1048576"
printf "Meeting notes 2026-11-03\n- move funds after audit\n- use the cold wallet\n" > $W/notes.txt
printf "Wallet recovery passphrase: CORAL-HARBOR-8812\nkeep this offline!\n" > $W/recovery.txt
printf "shopping: milk, eggs, coffee\n" > $W/todo.txt
# a tiny real JPEG, then EXIF tags with exiftool
printf '/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA=' | base64 -d > $W/IMG_2041.jpg
exiftool -q -overwrite_original -Make="PixelForge" -Model="PixelForge X2" -DateTimeOriginal="2026:11:02 18:44:10" \
  -GPSLatitude=47.6097 -GPSLatitudeRef=N -GPSLongitude=122.3331 -GPSLongitudeRef=W $W/IMG_2041.jpg
mmd -i "$I" ::/DCIM ::/docs
mcopy -i "$I" $W/IMG_2041.jpg ::/DCIM/
mcopy -i "$I" $W/notes.txt $W/todo.txt ::/docs/
mcopy -i "$I" $W/recovery.txt ::/docs/
mdel -i "$I" ::/docs/recovery.txt
cp $W/usb.img "$OUT"
rm -rf $W
