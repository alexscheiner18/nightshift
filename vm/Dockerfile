# The only container that can talk to libvirt: Python, libvirt's client library and one program, nothing else.
# It runs as "nobody", because libvirt looks up who is calling in the server's own list of users. The folder with the
# socket belongs to it, and what it puts there to the group of RE Bench's app container (10001). Only those two see it.
FROM ubuntu:26.04
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends python3-libvirt \
 && rm -rf /var/lib/apt/lists/* && install -d -o 65534 -g 10001 -m 2750 /vm
COPY rebench_vm.py /rebench_vm.py
USER 65534:65534
CMD ["python3", "-u", "/rebench_vm.py"]
