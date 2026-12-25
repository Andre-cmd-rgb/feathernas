#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# In the guest: count how often the data paths of ksmbd run, to be sure a test
# has used the path it is meant to test. probes.sh on | show
t=/sys/kernel/tracing; [ -d $t ] || t=/sys/kernel/debug/tracing
case $1 in
on)
  echo 0 > $t/events/kprobes/enable 2>/dev/null; : > $t/kprobe_events
  for f in ksmbd_tcp_read_payload ksmbd_vfs_read_payload ksmbd_work_splice_buf ksmbd_write_payload_copy \
           ksmbd_vfs_read ksmbd_vfs_write ksmbd_crypt_message ksmbd_sign_smb3_pdu smb2_linearize_write ksmbd_conn_abort \
           ksmbd_sign_stream_start ksmbd_sign_stream_feed ksmbd_sign_stream_finish; do
    echo "p:$f $f" >> $t/kprobe_events 2>/dev/null || echo "no probe on $f"
  done
  for e in $t/events/kprobes/*/trigger; do echo 'hist:keys=common_type' > "$e" 2>/dev/null; done
  echo 1 > $t/events/kprobes/enable ;;
show) grep -s . $t/kprobe_profile | awk '{printf "%-28s %s\n", $1, $2}' ;;
esac
