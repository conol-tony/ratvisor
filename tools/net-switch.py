#!/usr/bin/env python3
"""Runs ratvisor's switches, as they are compiled, between machines, and checks who gets each frame and every byte of it.

usage: net-switch.py OUT --local [--tree DIR] [--rounds N] [--seed N]      (run tools/build.sh first)
       net-switch.py OUT --shell [--no-nic] [--part run|kept|old|again|keys|boot|doubt] [--tree DIR]

OUT must not be there yet. It gets `report.txt`, `result.json` and, for each scenario, a capture of each port in both directions
(`SCENARIO/vmN.pcap`), which any reader of pcap files opens.

--local runs `net_run_switched` in an ordinary Linux program, as tools/test-regress.sh does: the machines' memory is at 4 GiB, and this script is their drivers, through the rings of virtio 0.9.5.
The network card, where a scenario has one, is made up here: an 82576 as far as rv_nic uses it, which never fails unless it is told to. What is right is worked out here once more, from the frame and the ports alone, by code that
shares nothing with the crates (`expected`, `Net.routes`).

--shell runs ratvisor in QEMU, with the switches, gateways and forwards typed, and Linux in five machines: the design's example, what
each of them can reach and what not, a port that is taken away from one that runs, and every refusal; then what of it the drive keeps. Outside is a program on the
other end of the card's cable (tools/net-uplink.py), or nothing with --no-nic. With a card there are five more parts: `old`, an area of 0.1; `again`, a switch deleted and
made again, a cold copy, a machine without memory, and `system report`; `keys`, a USB keyboard and a console while two machines and the wire flood; `boot`, `system boot`
while a switch has the card; `doubt`, a change that the drive fails at while the way outside is open.
"""
import argparse
import base64
import contextlib
import gzip
import importlib.util
import ipaddress
import json
import os
import random
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

CRATES = ("rv_hw rv_screen rv_serial rv_tables rv_setup rv_microcode rv_exit rv_volumes rv_state rv_switch rv_nvme rv_usb rv_area rv_nic "
          "rv_vm rv_net rv_term rv_shell ratvisor").split()

PRIVATE, UNPLUGGED, ACCESS, TRUNK = range(4)
PROFILE = 0x10C98086
SHUT, FRESH, OPEN = range(3)
ROUTER = bytes.fromhex("027261747601")
MANY = b"\xff" * 6

# ---------------------------------------------------------------------------------------------------------------------------
# The program: what the script asks for, one request after the other. Numbers are 8 bytes.
# ---------------------------------------------------------------------------------------------------------------------------

RT = r"""
use rv_hw::{Hw, Layout, hw_word_put};
use rv_net::{Lease, NO_TALK, NO_TALK_SIX, Six, Talk, TalkSix, Ways, Wires, admit, forget, forward_add, forward_back, forward_remove, forwarded, forwards_anew};
use rv_net::{held, hold, keep_shut, profile_now, release};
use rv_net::{leave, net_run_switched, no_lease, no_ways, no_wires, settle, stage_of, station_now, uplink_close, uplink_doubt, uplink_look, uplink_open, uplink_verify};
use rv_nic::nic_stop;
use rv_switch::{NO_NUMBER, add_switch, edit_gateway, edit_inherit, edit_port, edit_switch, edit_ungateway, edit_unplug, edit_unswitch, edit_unuplink};
use rv_switch::{edit_uplink, forward_row, gateway_row, graph_check, inherit, network_in, port_from, port_into, same_port, switch_row, uplink_from, uplink_row, number, plan, plug, unplug, vlan_in, vlans_in};
use rv_vm::{Turns, has, new_turns, owner_at, virtio_read};

unsafe extern "C" {
    safe fn script(hw: &mut Hw, layout: &Layout, turns: &mut Turns, lease: &mut Lease, ways: &mut Ways, fours: &mut [Talk; 4096], sixes: &mut [TalkSix; 4096], wires: &mut Wires);
}

#[unsafe(no_mangle)]
pub extern "C" fn t_run(hw: &mut Hw, layout: &Layout)
{
    let mut turns = new_turns();
    let mut lease = no_lease();
    let mut ways = no_ways();
    let mut fours = [NO_TALK; 4096];
    let mut sixes = [NO_TALK_SIX; 4096];
    let mut wires = no_wires();
    script(hw, layout, &mut turns, &mut lease, &mut ways, &mut fours, &mut sixes, &mut wires);
}

/// The length of what goes outside, from bit 32 on whether there was anything to do, and from bit 40 on where it is. `received`
/// is the length of what came from there.
#[unsafe(no_mangle)]
pub extern "C" fn t_net(hw: &mut Hw, layout: &Layout, turns: &mut Turns, lease: &mut Lease, ways: &mut Ways, fours: &mut [Talk; 4096], sixes: &mut [TalkSix; 4096], wires: &mut Wires, received: u64) -> u64
{
    let frame = net_run_switched(hw, layout, turns, lease, ways, fours, sixes, wires, received);
    frame.len % 0x1_0000_0000 + if frame.busy { 0x1_0000_0000 } else { 0 } + frame.at % 0x100_0000 * 0x100_0000_0000
}

#[unsafe(no_mangle)]
pub extern "C" fn t_do(hw: &mut Hw, lease: &mut Lease, ways: &mut Ways, fours: &mut [Talk; 4096], sixes: &mut [TalkSix; 4096], wires: &mut Wires, what: u64, vm: u64, a: u64, b: u64, vlans: &[u64; 8]) -> u64
{
    if what == 1 {
        return add_switch(&mut wires.graph, a, b, 0) as u64;
    }
    if what == 2 {
        // `a` is the mode and the count, 256 times that.
        return plug(&mut wires.graph, vm, true, a % 256, b, a / 256, vlans) as u64;
    }
    if what == 3 {
        wires.graph.ports[(vm % 64) as usize].mac = a;
        return graph_check(&wires.graph) as u64;
    }
    if what == 4 {
        admit(hw, wires, lease, fours, sixes, vm, a != 0);
        return 1;
    }
    if what == 5 {
        return settle(hw, wires, vm) as u64;
    }
    if what == 6 {
        leave(hw, wires, lease, fours, sixes, vm);
        return 1;
    }
    if what == 7 {
        hw_word_put(hw, owner_at(vm, a), b);
        return 1;
    }
    if what == 8 {
        return stage_of(hw, wires, vm);
    }
    if what == 9 {
        return wires.drops[(a % 128) as usize];
    }
    if what == 10 {
        return unplug(&mut wires.graph, vm) as u64;
    }
    if what == 11 {
        return inherit(&mut wires.graph, a, vm, b) as u64;
    }
    if what == 12 {
        wires.graph.uplink.mode = a;
        wires.graph.uplink.switch = b;
        wires.graph.uplink.count = 1;
        wires.graph.uplink.vlans = *vlans;
        return graph_check(&wires.graph) as u64;
    }
    if what == 13 {
        return edit_switch(&mut wires.graph, a, b, 0);
    }
    if what == 14 {
        return edit_unswitch(&mut wires.graph, a);
    }
    // From here on `b` has the switch in its lowest 16 bits, and above them the machines that run.
    if what == 15 {
        return edit_port(&mut wires.graph, b / 0x1_0000, vm, a % 256, b % 0x1_0000, a / 256, vlans);
    }
    if what == 16 {
        return edit_gateway(&mut wires.graph, b / 0x1_0000, lease.address, lease.mask, b % 0x1_0000, vlans[0], vlans[1], a);
    }
    if what == 17 {
        return edit_ungateway(&mut wires.graph, b / 0x1_0000, forwarded(ways), b % 0x1_0000, a);
    }
    if what == 18 {
        let station = station_now(hw);
        // Without a card it is one that is made up.
        let profile = if station == 0 { 0x10c9_8086 } else { profile_now(hw) };
        let station = if station == 0 { 0x0252_5600_00ff } else { station };
        return edit_uplink(&mut wires.graph, b / 0x1_0000, forwarded(ways), a % 256, b % 0x1_0000, a / 256, vlans, station, profile);
    }
    if what == 19 {
        return edit_unuplink(&mut wires.graph, b / 0x1_0000);
    }
    if what == 20 {
        return forward_add(wires, ways, a, vm, b);
    }
    if what == 21 {
        return forward_remove(ways, a);
    }
    if what == 22 {
        // Command 29 comes before the first, as in the shell.
        let mut free: usize = 0;
        while free < 63 && ways.ways[free] != 0 {
            free += 1;
        }
        return forward_back(wires, ways, free, a % 0x1_0000, vm, a / 0x1_0000, b);
    }
    if what == 29 {
        forwards_anew(wires, ways);
        return 0;
    }
    if what == 23 {
        forget(ways, vm);
        return 1;
    }
    if what == 24 {
        // `a` has the machines that are saved.
        return edit_unplug(&mut wires.graph, a, vm);
    }
    if what == 25 {
        // The network outside: ratvisor's address, the mask, the router and its card, and the name server; and what DHCP last offered, and with
        // which number.
        lease.address = vlans[0];
        lease.mask = vlans[1];
        lease.router = vlans[2];
        lease.names = vlans[4];
        lease.hosts[0] = vlans[2];
        lease.cards[0] = vlans[3];
        lease.offered = vlans[5];
        lease.transaction = vlans[6];
        lease.state = 3;
        lease.next = 0xffff_ffff_ffff;
        lease.until = 0xffff_ffff_ffff;
        return 1;
    }
    if what == 43 {
        // The network outside over IPv6: ratvisor's address, the router, and the last half of the machine's own address.
        lease.six.address = Six { high: vlans[0], low: vlans[1] };
        lease.six.router = Six { high: vlans[2], low: vlans[3] };
        lease.six.until = 0xffff_ffff_ffff;
        lease.six.router_until = 0xffff_ffff_ffff;
        lease.six.most = 1480;
        lease.six.places[(vm % 64) as usize] = a;
        return 1;
    }
    if what == 26 {
        return wires.graph.ports[vm as usize].binding;
    }
    if what == 27 {
        let p = plan(&wires.graph, vm);
        return if a < 32 { p.vlans[a as usize] } else if a == 32 { p.link } else if a == 33 { p.port } else if a == 34 { p.net } else { p.mac };
    }
    if what == 39 {
        // Word `b` of the sector on the drive: of the machine's port (among words that are 7), or of switch, gateway or uplink, or of a forward.
        let mut row = [7u64; 64];
        if a == 0 {
            port_into(&mut row, &wires.graph.ports[(vm % 64) as usize], vlans[0]);
        } else if a == 1 {
            row = switch_row(&wires.graph.switches[(vm % 8) as usize]);
        } else if a == 2 {
            row = gateway_row(&wires.graph.gateways[(vm % 16) as usize]);
        } else if a == 3 {
            row = uplink_row(&wires.graph.uplink);
        } else {
            let forward = forward_row(vlans[0], vlans[1], vlans[2], vlans[3]);
            return forward[(b % 8) as usize];
        }
        if b < 64 {
            return row[b as usize];
        }
        // And whether it is the same when it is read.
        return if a == 0 { same_port(&port_from(&row), &wires.graph.ports[(vm % 64) as usize]) } else { same_port(&uplink_from(&row), &wires.graph.uplink) } as u64;
    }
    if what == 38 {
        // What the driver of a machine's network card sees that has no table of interrupts yet: if there is one, and a byte of its configuration.
        return if a == 8 { has(hw, vm, 20) as u64 } else { virtio_read(hw, vm, 20, 20 + a) % 256 };
    }
    if what == 28 {
        return edit_inherit(&mut wires.graph, 0, a, vm, b);
    }
    // The uplink's steps, for the one that the graph has.
    if what == 30 {
        let want = wires.graph.uplink;
        return uplink_verify(hw, wires, lease, fours, sixes, &want);
    }
    if what == 31 {
        return uplink_open(hw, wires);
    }
    if what == 32 {
        return uplink_doubt(hw, wires, lease, fours, sixes) as u64;
    }
    if what == 33 {
        return uplink_close(hw, wires, lease, fours, sixes);
    }
    if what == 34 {
        let look = uplink_look(hw, wires);
        return if a == 0 { look.stage } else if a == 1 { look.why } else if a == 2 { look.works as u64 } else if a == 3 { look.role } else { look.stopped as u64 };
    }
    if what == 35 {
        return if a == 0 { wires.wire_refused } else { wires.wire_full };
    }
    if what == 40 {
        hold(hw, wires, lease, fours, sixes, vm);
        return 1;
    }
    if what == 42 {
        keep_shut(wires, vm);
        return 1;
    }
    if what == 41 {
        release(wires, vm);
        return held(wires, vm) as u64;
    }
    if what == 37 {
        return nic_stop(hw) as u64;
    }
    if what == 36 {
        // Another uplink than the one that was looked at: its policy, or the card that it is for.
        wires.graph.uplink.binding += a;
        wires.graph.uplink.mac ^= b;
        wires.graph.uplink.profile ^= vlans[0];
        return 1;
    }
    0
}

/// What the parsers say of `len` bytes, which `b` more are behind.
#[unsafe(no_mangle)]
pub extern "C" fn t_text(what: u64, bytes: &[u8; 64], from: u64, to: u64) -> u64
{
    let text: &[u8] = bytes;
    if what == 0 {
        return vlan_in(text, from as usize, to as usize);
    }
    if what == 1 {
        let v = vlans_in(text, from as usize, to as usize);
        let mut all = v.count;
        let mut i: u64 = 0;
        while i < 4 {
            all = all * 0x1000 + v.vlans[i as usize] % 0x1000;
            i += 1;
        }
        return all;
    }
    if what == 2 {
        return network_in(text, from as usize, to as usize);
    }
    let n = number(text, from as usize, to as usize, 65535);
    if n == NO_NUMBER { 0xffff_ffff } else { n }
}
"""

C = r"""
#include "layout.h"
typedef unsigned char u8; typedef unsigned short u16; typedef unsigned int u32; typedef unsigned long long u64;
extern u64 shared_words[], vm_ranges[], rv_mac[], rv_buffer[], area_memory[];
static u64 clock_set, clock_now;
u64 __real_hw_tsc(void *hw), __real_hw_tsc_khz(void *hw);
u64 __wrap_hw_tsc(void *hw) { return clock_set ? clock_now * 1000 : __real_hw_tsc(hw); }
u64 __wrap_hw_tsc_khz(void *hw) { return clock_set ? 1 : __real_hw_tsc_khz(hw); }
extern void (*__init_array_start[])(void), (*__init_array_end[])(void);
void t_run(void *hw, u64 *layout);
u64 t_net(void *, u64 *, void *, void *, void *, void *, void *, void *, u64);
u64 t_text(u64, u8 *, u64, u64);
u64 t_do(void *, void *, void *, void *, void *, void *, u64, u64, u64, u64, u64 *);
static long sys(long n, long a, long b, long c, long d, long e, long f) {
    register long r10 asm("r10") = d, r8 asm("r8") = e, r9 asm("r9") = f; long r;
    asm volatile("syscall" : "=a"(r) : "a"(n), "D"(a), "S"(b), "d"(c), "r"(r10), "r"(r8), "r"(r9) : "rcx", "r11", "memory");
    return r;
}
static void end(int code) { for (;;) sys(231, code, 0, 0, 0, 0, 0); }
static void say(const void *p, u64 n) { while (n) { long k = sys(1, 1, (long)p, n, 0, 0, 0); if (k <= 0) end(4); p = (const u8 *)p + k; n -= k; } }
static int hear(void *p, u64 n) { while (n) { long k = sys(0, 0, (long)p, n, 0, 0, 0); if (k <= 0) return 0; p = (u8 *)p + k; n -= k; } return 1; }

/* Machine N's 2 MiB are at 4 GiB + N * 2 MiB. Its rings have 128 places: what it gets at 0x10000, and what it sends at 0x20000. */
#define BASE 0x100000000ull
#define SIZE 0x200000ull
#define GOT 0x10000ull
#define SENT 0x20000ull
#define GOT_DATA 0x80000ull
#define SENT_DATA 0x100000ull
#define TABLE 0x30000ull
static u8 *memory(u64 vm) { return (u8 *)(BASE + vm * SIZE); }
static u64 *at(u64 vm, u64 word) { return &shared_words[24576 + vm * 64 + word]; }
#define R16(m, a) (*(volatile u16 *)((m) + (a)))
#define R32(m, a) (*(volatile u32 *)((m) + (a)))
#define R64(m, a) (*(volatile u64 *)((m) + (a)))
static u16 seen[64][2];
static void start(u64 vm) {
    u8 *m = memory(vm);
    for (u64 i = 0; i < SIZE; i += 8) R64(m, i) = 0;
    vm_ranges[vm * 2] = BASE + vm * SIZE; vm_ranges[vm * 2 + 1] = SIZE;
    for (int i = 1; i < 62; i++) *at(vm, i) = 0;
    *at(vm, 3) = 1; *at(vm, 41) = 4;
    *at(vm, 52) = GOT / 4096; *at(vm, 53) = 0xffff; *at(vm, 57) = SENT / 4096; *at(vm, 58) = 0xffff;
    R16(m, GOT + 2048) = R16(m, SENT + 2048) = 1;
    seen[vm][0] = seen[vm][1] = 0;
}
static void offer(u8 *m, u64 ring, u64 to, u64 len, u64 flags) {
    u64 idx = R16(m, ring + 2050), n = idx % 128;
    R64(m, ring + n * 16) = to + n * 2048; R32(m, ring + n * 16 + 8) = len; R16(m, ring + n * 16 + 12) = flags; R16(m, ring + n * 16 + 14) = 0;
    R16(m, ring + 2052 + n * 2) = n; R16(m, ring + 2050) = idx + 1;
}
u8 __wrap_hw_in8(void *h, u16 port) { return port == 0x3fd ? 0x20 : 0; }
void __wrap_hw_out8(void *h, u16 port, u8 v) {}
u64 __wrap_hw_rdmsr(void *h, u32 i) { return 0; }
void __wrap_hw_wrmsr(void *h, u32 i, u64 v) {}
void __wrap_hw_ipi(void *h, u64 to, u64 c) {}
u64 __wrap_hw_vmread(void *h, u64 field, u64 *out) { *out = 0; return 0; }
u64 __wrap_hw_vmwrite(void *h, u64 field, u64 value) { return 0; }

/* The card: registers; frames that it sent, as they were in memory; and what it does wrong. */
static u32 card[0x4000]; static u64 card_there, card_profile, card_link, card_stuck, card_took, card_gave, sent_long[256]; static u8 sent[256][2048];
#define CARD(a) card[(a) / 4]
u64 __wrap_hw_nic_there(void *h) { return card_there; }
u64 __wrap_hw_nic_profile(void *h) { return card_profile; }
u64 __wrap_hw_nic_get(void *h, u64 a) {
    if (!card_there || a >= 0x10000) end(7);
    if (a == 8) return card_link ? 2 : 0;
    return a == 0x10 ? 0x200 : a == 0x20 ? CARD(a) | 1u << 28 : CARD(a);
}
void __wrap_hw_nic_put(void *h, u64 a, u64 v) {
    if (!card_there || a >= 0x10000) end(7);
    if (a == 0 && v >> 26 & 1) {                        /* a reset: the rings are off */
        CARD(0xc028) = CARD(0xe028) = CARD(0x100) = 0; card_took = card_gave = 0; CARD(0) = v & ~(1u << 26);
        return;
    }
    CARD(a) = v;
    while (a == 0xe018 && !card_stuck && CARD(0xe028) >> 25 & 1 && card_gave != v) {
        u64 *d = (u64 *)(((u64)CARD(0xe004) << 32 | CARD(0xe000)) + card_gave * 16), n = d[1] & 0xffff;
        static u64 all;
        if (n > 2048) end(8);
        if (card_link && sent_long[all % 256] == 0) {
            for (u64 i = 0; i < n; i++) sent[all % 256][i] = ((u8 *)d[0])[i];
            sent_long[all++ % 256] = n;
        }
        d[1] = 1ull << 32; card_gave = (card_gave + 1) % 64;
    }
}
/* A frame comes over the wire: 1 if it is in the ring now. */
static u64 comes(u8 *data, u64 n) {
    if (!card_there || !card_link || !(CARD(0x100) >> 1 & 1) || !(CARD(0xc028) >> 25 & 1) || card_took == CARD(0xc018)) return 0;
    u64 mine = 1, all = data[0] & 1; for (int i = 0; i < 6; i++) if (data[i] != (u8)(rv_mac[0] >> i * 8)) mine = 0;
    if (!mine && !all && !(CARD(0x100) >> 3 & 1)) return 0;
    u64 *d = (u64 *)(((u64)CARD(0xc004) << 32 | CARD(0xc000)) + card_took * 16);
    for (u64 i = 0; i < n; i++) ((u8 *)d[0])[i] = data[i];
    d[1] = 3 | n << 32; card_took = (card_took + 1) % 64;
    return 1;
}

void script(void *hw, u64 *layout, void *turns, void *lease, void *ways, void *fours, void *sixes, void *wires) {
    static u8 data[4096];
    u64 q[13], r;
    while (hear(q, sizeof q)) {                         /* what, vm, a, b, and eight numbers more; and the bytes' length */
        u64 vm = q[1] % 64; u8 *m = memory(vm);
        if (q[12] > sizeof data || !hear(data, q[12])) end(5);
        r = 0;
        if (q[0] < 100) r = t_do(hw, lease, ways, fours, sixes, wires, q[0], vm, q[2], q[3], q + 4);
        else if (q[0] == 100) start(vm);
        else if (q[0] == 101) {                         /* sends: ten bytes that nobody is to see, and the frame */
            u64 n = R16(m, SENT + 2050) % 128; u8 *to = m + SENT_DATA + n * 2048;
            for (int i = 0; i < 10; i++) to[i] = 0xa5;
            for (u64 i = 0; i < q[12]; i++) to[10 + i] = data[i];
            offer(m, SENT, SENT_DATA, 10 + q[12], 0);
        } else if (q[0] == 102) {                       /* has room for `a` more */
            for (u64 i = 0; i < q[2]; i++) {
                u64 n = R16(m, GOT + 2050) % 128;
                for (u64 k = 0; k < 2048; k++) m[GOT_DATA + n * 2048 + k] = 0xee;
                offer(m, GOT, GOT_DATA, 2048, 2);
            }
        } else if (q[0] == 103) {                       /* what it got: how many, and each one's length and 2048 bytes */
            u16 now = R16(m, GOT + 4098); r = (u16)(now - seen[vm][0]);
            say(&r, 8);
            while (seen[vm][0] != now) {
                u64 k = seen[vm][0]++ % 128, n = R32(m, GOT + 4100 + k * 8) % 128, len = R32(m, GOT + 4104 + k * 8);
                say(&len, 8); say(m + GOT_DATA + n * 2048, 2048);
            }
            continue;
        } else if (q[0] == 104) r = R16(m, SENT + 4098);                        /* how many were taken from it */
        else if (q[0] == 105) {                         /* the network's turn, with a frame from outside if there are bytes; then what goes there */
            u8 *shared = (u8 *)rv_buffer[0];
            for (u64 i = 0; i < q[12]; i++) shared[131072 + 10 + i] = data[i];
            r = t_net(hw, layout, turns, lease, ways, fours, sixes, wires, q[12]);
            say(&r, 8);
            say(shared + (r >> 40), r & 0xffffffff);
            continue;
        } else if (q[0] == 107) r = t_text(q[2], data, q[3], q[4]);
        else if (q[0] == 106) rv_mac[0] = q[2];
        else if (q[0] == 116) { clock_set = 1; clock_now = q[2]; }              /* from now on the time is `a` seconds */
        else if (q[0] == 111) { card_there = q[2]; card_profile = q[3]; card_link = 1; card_stuck = 0; }
        else if (q[0] == 112) r = comes(data, q[12]);
        else if (q[0] == 115) CARD(q[2]) = q[3];        /* a register of the card changes, and nobody says so */
        else if (q[0] == 113) {                         /* what the card sent */
            static u64 next; for (r = 0; r < 256 && sent_long[(next + r) % 256]; r++) {}
            say(&r, 8);
            for (; r; r--, next++) { say(&sent_long[next % 256], 8); say(sent[next % 256], 2048); sent_long[next % 256] = 0; }
            continue;
        } else if (q[0] == 114) { card_link = q[2]; card_stuck = q[3]; }
        else if (q[0] == 108) {                         /* MSI-X is on, and vector `b` is for a change of the card's configuration; masked if `a` */
            *at(vm, 2) = 1; *at(vm, 44) = 0; *at(vm, 46) = TABLE; *at(vm, 48) = 2;
            R32(m, TABLE) = 0xfee00000; R32(m, TABLE + 4) = 0; R32(m, TABLE + 8) = q[3]; R32(m, TABLE + 12) = q[2];
        } else if (q[0] == 110) r = (u16)(R16(m, GOT + 2050) - R16(m, GOT + 4098));    /* how much room is left */
        else if (q[0] == 109) {                       /* whether that interrupt was sent since */
            u64 *word = &shared_words[45568 + vm * 512 + q[3] / 64];
            r = *word >> q[3] % 64 & 1; *word = 0;
        }
        else end(6);
        say(&r, 8);
    }
}
static u64 layout[11]; static u8 *block;
static void fault(int signal, void *info, u64 *context) {
    static char t[] = "fault at 0x0000000000000000\n"; u64 a = context[21];
    for (int i = 26; i > 10; i--, a /= 16) t[i] = "0123456789abcdef"[a % 16];
    sys(1, 2, (long)t, sizeof t - 1, 0, 0, 0); end(3);
}
void t_main(void) {
    u64 action[4] = {(u64)fault, 0x04000004, (u64)fault, 0};
    sys(13, 4, (long)action, 0, 8, 0, 0); sys(13, 11, (long)action, 0, 8, 0, 0); sys(13, 7, (long)action, 0, 8, 0, 0);
    if (sys(9, BASE, 0x40000000, 3, 0x4022 | 0x100000, -1, 0) != (long)BASE) end(2);
    rv_buffer[0] = sys(9, 0, 0x800000, 3, 0x4022, -1, 0);
    area_memory[0] = sys(9, 0, RV_WORK, 3, 0x4022, -1, 0);
    layout[0] = RV_BASE; layout[1] = RV_IMAGE_MAX; layout[7] = 4; layout[8] = 5;
    for (void (**f)(void) = __init_array_start; f < __init_array_end; f++) (*f)();
    t_run(block, layout);
    end(0);
}
void t_begin(void) {
    block = (u8 *)((sys(9, 0, 2 * RV_CPU_BLOCK, 3, 0x4022, -1, 0) + RV_CPU_BLOCK - 1) & ~(RV_CPU_BLOCK - 1ll));
    u64 top = (u64)block + RV_CPU_BLOCK - 8, *record = (u64 *)(block + CPU_DATA + 0x80);
    *(u64 *)top = (u64)block + CPU_STACK_LIMIT; record[1] = record[4] = top;
    asm volatile("mov %0, %%rsp; call t_main" : : "r"(top - 8));
}
asm(".globl t_start\nt_start: and $-16, %rsp\n call t_begin\n hlt");
"""


def make(tree, out, first=None):
    """Compiles the program. The result is its path. What a driver reads of its card are functions of rv_vm's own, so a copy of that crate is
    taken where they are public, which is all that differs, and that and the crates that use it are compiled again. From the crate `first` on, if
    that is an earlier one, all are, and not taken from the build: tests of this script itself use that."""
    first = min(first or "rv_vm", "rv_vm", key=CRATES.index)
    home = Path(os.environ.get("RATTLE_HOME", Path.home() / ".rattle"))
    rattle, library = home / "bin/rattle", home / "toolchain/root/bazel-out/k8-fastbuild/bin/library"
    core = library / "core"
    out.mkdir(parents=True)

    def run(*args, **more):
        subprocess.run([str(a) for a in args], check=True, cwd=tree, **more)

    interfaces = ["--interface", core / "core.rti", "--codegen-interface", core / "core.rtc"]
    bodies, objects = [core / "core.rtg"], []

    def compile_crate(name, root):
        run(rattle, "interface", "--crate-name", name, "--output", out / f"{name}.rti", "--codegen-output", out / f"{name}.rtc", *interfaces, root)
        run(rattle, "bodies", "--crate-name", name, "--output", out / f"{name}.rtb", "--export-output", out / f"{name}.rtg", *interfaces, root)
        run(rattle, "object", "--crate-name", name, "--output", out / f"{name}.rts", out / f"{name}.rtb", *bodies)

    shown, count = re.subn(r"(?m)^fn (virtio_read|has)\(", r"pub fn \1(", (tree / "crates/rv_vm/src/lib.rt").read_text())
    if count != 2:
        raise SystemExit("net-switch.py: no virtio_read or has in rv_vm")
    (out / "rv_vm.rt").write_text(shown)
    for n, crate in enumerate(CRATES):
        built = tree / "build"
        if n >= CRATES.index(first):
            built = out
            compile_crate(crate, out / "rv_vm.rt" if crate == "rv_vm" else tree / "crates" / crate / "src/lib.rt")
        interfaces += ["--interface", built / f"{crate}.rti", "--codegen-interface", built / f"{crate}.rtc"]
        bodies.append(built / f"{crate}.rtg")
        objects.append(built / f"{crate}.rts")
    (out / "netswitch.rt").write_text(RT)
    (out / "netswitch.c").write_text(C)
    compile_crate("netswitch", out / "netswitch.rt")
    objects.append(out / "netswitch.rts")
    run(rattle, "imports", "--crate-name", "netswitch", "--output", out / "imports.o", *objects, core / "core.rts")
    run("gcc", "-c", "-O1", "-ffreestanding", "-fno-stack-protector", "-fno-pic", "-mno-red-zone", "-mgeneral-regs-only", "-Iboot",
        "-o", out / "netswitch.o", out / "netswitch.c")
    names = "shared_words vm_ranges rv_mac rv_buffer area_memory".split()
    run("objcopy", *[f"--globalize-symbol={n}" for n in names], "build/hv.o", out / "hv.o")
    wraps = [f"--wrap={n}" for n in "hw_out8 hw_in8 hw_rdmsr hw_wrmsr hw_ipi hw_vmread hw_vmwrite hw_nic_there hw_nic_profile hw_nic_get hw_nic_put hw_tsc hw_tsc_khz".split()]
    run("ld", "-m", "elf_x86_64", "-static", "-nostdlib", "-z", "noexecstack", "--no-warn-rwx-segments", "-T", "boot/hv.ld", "-e", "t_start", *wraps,
        "-o", out / "netswitch.image", out / "hv.o", out / "netswitch.o", out / "imports.o")
    run(rattle, "link", "--unproved", "--crate-name", "netswitch", "--table-space", "65536", "--output", out / "netswitch",
        "--image", out / "netswitch.image", *objects, core / "core.rts")
    (out / "netswitch").chmod(0o755)
    return out / "netswitch"


# ---------------------------------------------------------------------------------------------------------------------------
# What is right, by the ports alone.
# ---------------------------------------------------------------------------------------------------------------------------

TAGS = {0x8100, 0x88a8, 0x9100, 0x9200, 0x9300}


def take_in(port, frame):
    """The VLAN and the frame without its tag, or None if it may not come in at the port."""
    if port["mode"] not in (ACCESS, TRUNK) or not 14 <= len(frame) <= 1518:
        return None
    source, kind = frame[6:12], int.from_bytes(frame[12:14], "big")
    if source != port["mac"] or frame[0:5] == b"\x01\x80\xc2\x00\x00" and frame[5] < 16:
        return None
    if port["mode"] == ACCESS:
        return None if kind in TAGS or len(frame) > 1514 else (port["vlans"][0], frame)
    if kind != 0x8100 or len(frame) < 18 or int.from_bytes(frame[16:18], "big") in TAGS:
        return None
    vlan = int.from_bytes(frame[14:16], "big") & 0xfff
    return (vlan, frame[:12] + frame[16:]) if vlan in port["vlans"] else None


def expected(ports, sender, frame):
    """What each machine is to get: {machine: bytes}."""
    came = take_in(ports[sender], frame)
    if came is None:
        return {}
    vlan, plain = came
    gets = {}
    for vm, port in ports.items():
        if vm == sender or port["mode"] not in (ACCESS, TRUNK) or port["switch"] != ports[sender]["switch"] or vlan not in port["vlans"]:
            continue
        if plain[0] & 1 or plain[:6] == port["mac"]:
            gets[vm] = plain if port["mode"] == ACCESS else plain[:12] + b"\x81\x00" + vlan.to_bytes(2, "big") + plain[12:]
    return gets


# ---------------------------------------------------------------------------------------------------------------------------
# The machines' side.
# ---------------------------------------------------------------------------------------------------------------------------

class Wrong(Exception):
    pass


class Lab:
    def __init__(self, program, folder, report):
        folder.mkdir(parents=True)
        self.folder, self.report, self.checks, self.frames, self.ticks = folder, report, 0, 0, 0
        self.errors = open(folder / "stderr.txt", "w+b")
        self.program = subprocess.Popen([program], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors)
        self.ports, self.captures, self.card = {}, {}, False

    def end(self):
        self.program.stdin.close()
        code = self.program.wait(timeout=20)
        for f in self.captures.values():
            f.close()
        self.errors.close()
        return code

    def read(self, n):
        data = self.program.stdout.read(n)
        if len(data) != n:
            raise Wrong(f"the program ended ({self.program.wait(timeout=20)})")
        return data

    def ask(self, what, vm=0, a=0, b=0, more=(), data=b""):
        numbers = list(more) + [0] * (8 - len(more))
        self.program.stdin.write(struct.pack("<13Q", what, vm, a, b, *numbers, len(data)) + data)
        self.program.stdin.flush()
        return struct.unpack("<Q", self.read(8))[0]

    def turn(self, frame=b""):
        """One turn of the network, with a frame from outside or none. The result is what goes there, and whether there was anything to do."""
        if frame:
            self.capture("wire", frame)
        if self.card and frame:
            self.is_("the card has the frame", self.ask(112, data=frame), 1)
            frame = b""
        numbers = [105, 0, 0, 0] + [0] * 8
        self.program.stdin.write(struct.pack("<13Q", *numbers, len(frame)) + frame)
        self.program.stdin.flush()
        r = struct.unpack("<Q", self.read(8))[0]
        out = self.read(r % 2**32)
        if out:
            self.capture("wire", out)
        return out, bool(r >> 32 & 1)

    def sent(self):
        """What the card sent since, if there is one."""
        frames = []
        for _ in range(self.ask(113) if self.card else 0):
            size, data = struct.unpack("<Q", self.read(8))[0], self.read(2048)
            frames.append(data[:size])
            self.capture("wire", data[:size])
        return frames

    def direct(self, profile=0x10C98086, mac=None):
        """From here on ratvisor drives the card itself."""
        self.card = True
        self.ask(106, 0, int.from_bytes(mac or CARD, "little"))
        self.ask(111, 0, 1, profile)

    def text(self, what, text, before=b"", behind=b""):
        data = (before + text + behind).ljust(64, b" ")
        return self.ask(107, 0, what, len(before), [len(before) + len(text)], data)

    def is_(self, what, got, want):
        self.checks += 1
        if got != want:
            raise Wrong(f"{what}: {got!r}, not {want!r}")

    def capture(self, vm, frame):
        if vm not in self.captures:
            f = self.captures[vm] = open(self.folder / f"vm{vm}.pcap", "wb")
            f.write(struct.pack("<IHHiIII", 0xa1b2c3d4, 2, 4, 0, 0, 2048, 1))
        self.ticks += 1
        self.captures[vm].write(struct.pack("<IIII", self.ticks // 1000000, self.ticks % 1000000, len(frame), len(frame)) + frame)

    def machine(self, vm, mode=PRIVATE, switch=0, vlans=(), room=32, admit=True):
        mac = bytes([2, 0x52, 0x56, 0, 1, vm])
        self.ask(100, vm)
        self.ask(3, vm, int.from_bytes(mac, "big"))
        self.ask(7, vm, 6, int.from_bytes(mac, "little"))
        self.ports[vm] = {"mode": PRIVATE, "switch": 0, "vlans": [], "mac": mac}
        self.room(vm, room)
        if mode != PRIVATE:
            self.plug(vm, mode, switch, vlans, admit)

    def plug(self, vm, mode, switch, vlans, admit=True, works=1):
        self.is_(f"plug {vm}", self.ask(2, vm, mode + 256 * len(vlans), switch, vlans), works)
        if works:
            self.ports[vm].update(mode=mode, switch=switch, vlans=list(vlans))
            if admit:
                self.ask(4, vm)

    def room(self, vm, n):
        self.ask(102, vm, n)

    def send(self, vm, frame):
        self.frames += 1
        self.capture(vm, frame)
        self.ask(101, vm, data=frame)

    def got(self, vm):
        """The frames that a machine has got since, with what is around each looked at."""
        frames = []
        for _ in range(self.ask(103, vm)):
            size, data = struct.unpack("<Q", self.read(8))[0], self.read(2048)
            self.is_("the ten bytes before a frame", data[:10], bytes(10))
            self.is_("what is behind a frame", data[size:].strip(b"\xee"), b"")
            self.capture(vm, data[10:size])
            frames.append(data[10:size])
        return frames

    def run(self, most=200):
        """Runs the network until it has nothing to do. The result is what went outside."""
        out = []
        for _ in range(most):
            frame, busy = self.turn()
            if frame:
                out.append(frame)
            if not busy:
                return out + self.sent()
        raise Wrong("the network does not come to rest")

    def deliver(self, vm, frame, want=None):
        """Sends one frame, and looks that just those get it that should, once, and every byte is right."""
        want = expected(self.ports, vm, frame) if want is None else want
        self.send(vm, frame)
        self.run()
        for other in self.ports:
            got = self.got(other)
            self.is_(f"how many frames machine {other} gets of one from {vm}", len(got), int(other in want))
            if got:
                self.is_(f"the bytes that machine {other} gets of one from {vm}", got[0], want[other])
            self.room(other, len(got))
        return want


def frame_of(to, source, body, kind=0x0800, tag=None, tag_type=0x8100):
    head = to + source + (struct.pack(">HH", tag_type, tag) if tag is not None else b"")
    return head + kind.to_bytes(2, "big") + body


def body_of(n, seed=0):
    return bytes((i * 7 + i // 251 + seed) % 256 for i in range(n))


def dhcp(mac, tag=None):
    udp = struct.pack(">HHHH", 68, 67, 308, 0) + b"\x01\x01\x06\0" + bytes(24) + mac + bytes(202) + bytes.fromhex("63825363350101ff") + bytes(56)
    ip = struct.pack(">BBHHHBBHII", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0x79a6, 0, 0xffffffff)
    return frame_of(MANY, mac, ip + udp, tag=tag)


def arp(mac, own, asks, kind=1):
    return frame_of(MANY, mac, struct.pack(">HHBBH", 1, 0x800, 6, 4, kind) + mac + own + bytes(6) + asks + bytes(18), kind=0x0806)


# ---- The scenarios. Machines 0, 1 and 2 are the three; more are there only where one says so.

def three(lab, two_vlans=False, room=32):
    """0 and 1 at access ports of VLAN 10 of switch 7, and 2 at a trunk there with 10 and 20."""
    lab.is_("a switch", lab.ask(1, 0, 7, 1), 1)
    lab.is_("another", lab.ask(1, 0, 9, 2), 1)
    lab.machine(0, ACCESS, 7, [10])
    lab.machine(1, ACCESS, 7, [20 if two_vlans else 10], room=room)
    lab.machine(2, TRUNK, 7, [10, 20])


def mac(lab, vm):
    return lab.ports[vm]["mac"]


def unicast(lab, rng, rounds):
    three(lab)
    for size in (0, 1, 46, 100, 1499, 1500):
        want = lab.deliver(0, frame_of(mac(lab, 1), mac(lab, 0), body_of(size)))
        lab.is_("only machine 1", list(want), [1])
        want = lab.deliver(1, frame_of(mac(lab, 0), mac(lab, 1), body_of(size, 3)))
        lab.is_("only machine 0", list(want), [0])
    lab.is_("nobody has that card", lab.deliver(0, frame_of(bytes.fromhex("025256000177"), mac(lab, 0), body_of(60))), {})
    lab.is_("not back to itself", lab.deliver(0, frame_of(mac(lab, 0), mac(lab, 0), body_of(60))), {})


def lengths(lab, rng, rounds):
    """1514 bytes become 1518 at the trunk, and 1514 again."""
    three(lab)
    body = body_of(1500)
    want = lab.deliver(0, frame_of(mac(lab, 2), mac(lab, 0), body))
    lab.is_("with its tag", [(k, len(v)) for k, v in want.items()], [(2, 1518)])
    want = lab.deliver(2, frame_of(mac(lab, 0), mac(lab, 2), body, tag=10))
    lab.is_("without it", [(k, len(v)) for k, v in want.items()], [(0, 1514)])
    for tag in (0xa00a, 0x100a, 0xf00a):            # what else a tag says is not the switch's, and does not go on
        lab.deliver(2, frame_of(mac(lab, 0), mac(lab, 2), body, tag=tag))
    for size in (1501, 1502, 1504, 1505, 1600):     # too long without a tag, and with one
        lab.is_("too long", lab.deliver(0, frame_of(mac(lab, 1), mac(lab, 0), body_of(size))), {})
    for size in (1501, 1502, 1600):
        lab.is_("too long with a tag", lab.deliver(2, frame_of(mac(lab, 0), mac(lab, 2), body_of(size), tag=10)), {})


def tags(lab, rng, rounds):
    three(lab, two_vlans=True)
    lab.is_("VLAN 10", list(lab.deliver(2, frame_of(MANY, mac(lab, 2), body_of(80), tag=10))), [0])
    lab.is_("VLAN 20", list(lab.deliver(2, frame_of(MANY, mac(lab, 2), body_of(80), tag=20))), [1])
    lab.is_("not between them", lab.deliver(0, frame_of(mac(lab, 1), mac(lab, 0), body_of(80))), {})
    for what, frame in {
        "a VLAN that the trunk has not": frame_of(MANY, mac(lab, 2), body_of(80), tag=30),
        "VLAN 0": frame_of(MANY, mac(lab, 2), body_of(80), tag=0),
        "VLAN 4095": frame_of(MANY, mac(lab, 2), body_of(80), tag=4095),
        "no tag at a trunk": frame_of(MANY, mac(lab, 2), body_of(80)),
        "no tag, and the VLAN where it would be": frame_of(MANY, mac(lab, 2), b"\0\x0a" + body_of(80)),
        "a provider's tag": frame_of(MANY, mac(lab, 2), body_of(80), tag=10, tag_type=0x88a8),
        "a tag in a tag": frame_of(MANY, mac(lab, 2), b"\0\x14" + body_of(80), tag=10, kind=0x8100),
        "a provider's tag in a tag": frame_of(MANY, mac(lab, 2), b"\0\x14" + body_of(80), tag=10, kind=0x88a8),
        "a tag that is cut": MANY + mac(lab, 2) + b"\x81\0\0",
        "a tag and nothing else": MANY + mac(lab, 2) + b"\x81\0\0\x0a",
    }.items():
        before = lab.ask(9, a=2 * 2)
        lab.is_(what, lab.deliver(2, frame), {})
        lab.is_(what + " is counted", lab.ask(9, a=2 * 2), before + 1)
    lab.is_("a tag at an access port", lab.deliver(0, frame_of(MANY, mac(lab, 0), body_of(80), tag=10)), {})


def same_vlan(lab, rng, rounds):
    """The same VLAN at two switches is two networks."""
    three(lab)
    lab.machine(3, ACCESS, 9, [10])
    lab.machine(4, TRUNK, 9, [10, 20])
    lab.is_("at the first", sorted(lab.deliver(0, frame_of(MANY, mac(lab, 0), body_of(60)))), [1, 2])
    lab.is_("at the second", sorted(lab.deliver(3, frame_of(MANY, mac(lab, 3), body_of(60)))), [4])
    lab.is_("not to a card of the other", lab.deliver(0, frame_of(mac(lab, 3), mac(lab, 0), body_of(60))), {})
    lab.is_("nor from there", lab.deliver(4, frame_of(mac(lab, 2), mac(lab, 4), body_of(60), tag=10)), {})


def sources(lab, rng, rounds):
    three(lab)
    for source in (mac(lab, 1), ROUTER, MANY, bytes(6), bytes([2, 0x52, 0x56, 0, 1, 9]), bytes([3]) + mac(lab, 0)[1:]):
        lab.is_("not its own card", lab.deliver(0, frame_of(mac(lab, 2), source, body_of(60))), {})
    lab.is_("counted", lab.ask(9, a=0), 6)
    lab.is_("for bridges only", lab.deliver(0, frame_of(bytes.fromhex("0180c200000e"), mac(lab, 0), body_of(60))), {})


def flood(lab, rng, rounds):
    """All 64 ports, and each gets one."""
    lab.is_("a switch", lab.ask(1, 0, 7, 1), 1)
    for vm in range(64):
        lab.machine(vm, *((TRUNK, 7, [5, 10, 4094]) if vm % 3 == 2 else (ACCESS, 7, [10])))
    for vm in (0, 2, 63):
        tag = 10 if vm % 3 == 2 else None
        lab.is_("all the others", len(lab.deliver(vm, frame_of(MANY, mac(lab, vm), body_of(1500), tag=tag))), 63)
    lab.is_("the trunks", len(lab.deliver(2, frame_of(MANY, mac(lab, 2), body_of(1500), tag=4094))), 20)


def busy(lab, rng, rounds):
    """A machine without room gets nothing, holds nobody up, and gets nothing late or twice."""
    three(lab, room=0)
    lab.machine(3, ACCESS, 7, [10])                            # after the one without room, and of the same kind
    frames = [frame_of(MANY, mac(lab, 0), body_of(200, n)) for n in range(5)]
    for f in frames:
        lab.send(0, f)
    lab.run()
    lab.is_("those with room", [len(f) for f in lab.got(2)], [218] * 5)
    lab.is_("and after it", lab.got(3), frames)
    lab.is_("the one without", lab.got(1), [])
    lab.is_("counted", lab.ask(9, a=3), 5)
    lab.is_("all taken", lab.ask(104, 0), 5)
    lab.room(1, 1)
    lab.room(2, 5)
    lab.run()
    lab.is_("nothing late", lab.got(1), [])
    for f in frames[:2]:
        lab.send(0, f)
    lab.run()
    lab.is_("one, where there is room for one", lab.got(1), frames[:1])


def shut(lab, rng, rounds):
    """Another generation of the owner, or of the port, has no network until it is let in; and none of what it sent before."""
    three(lab)
    hello = frame_of(MANY, mac(lab, 1), body_of(90))
    lab.is_("before", len(lab.deliver(1, hello)), 2)
    lab.ask(7, 1, 0, 5)                                        # another machine has the place
    lab.is_("stage", lab.ask(8, 1), SHUT)
    lab.is_("nothing from it", lab.deliver(1, hello, {}), {})
    lab.is_("only the other", list(lab.deliver(0, frame_of(MANY, mac(lab, 0), body_of(90)), {2: frame_of(MANY, mac(lab, 0), body_of(90), tag=10)})), [2])
    lab.is_("not settled", lab.ask(5, 1), 0)
    lab.ask(4, 1, 1)                                           # and it is let in as a clone
    lab.is_("stage", lab.ask(8, 1), FRESH)
    lab.is_("not yet", lab.deliver(1, hello, {}), {})
    ask = dhcp(mac(lab, 1))
    lab.is_("only what gives it an address", len(lab.deliver(1, ask)), 2)
    lab.is_("settled", lab.ask(5, 1), 1)
    lab.is_("once", lab.ask(5, 1), 0)
    lab.is_("then all", len(lab.deliver(1, hello)), 2)
    lab.ports[1].update(vlans=[20])                            # the port is moved, and the gate is shut by that alone
    lab.is_("moved", lab.ask(2, 1, ACCESS + 256, 7, [20]), 1)
    lab.is_("stage", lab.ask(8, 1), SHUT)
    lab.is_("nothing from it", lab.deliver(1, hello, {}), {})
    lab.ask(4, 1)
    lab.is_("the new VLAN", list(lab.deliver(1, hello)), [2])
    lab.ask(6, 1)
    lab.is_("left", lab.deliver(1, hello, {}), {})
    lab.is_("unplugged", lab.ask(10, 0), 1)
    lab.ports[0].update(mode=UNPLUGGED, switch=0, vlans=[])
    lab.ask(4, 0)
    lab.is_("nothing from it", lab.deliver(0, frame_of(MANY, mac(lab, 0), body_of(60))), {})
    lab.is_("nor to it", lab.deliver(2, frame_of(mac(lab, 0), mac(lab, 2), body_of(60), tag=10)), {})


def clone(lab, rng, rounds):
    """A clone's port is its parent's but for the card, and what still comes from the parent's card is dropped."""
    three(lab)
    lab.machine(5)
    child = bytes([2, 0x52, 0x56, 0, 9, 5])
    lab.is_("inherits", lab.ask(11, 5, 2, int.from_bytes(child, "big")), 1)
    lab.ports[5].update(mode=TRUNK, switch=7, vlans=[10, 20], mac=child)
    old, new = (frame_of(MANY, m, body_of(70), tag=20) for m in (mac(lab, 2), child))
    lab.is_("shut from the first", lab.deliver(5, old, {}), {})
    lab.ask(4, 5, 1)
    lab.is_("the parent's card", lab.deliver(5, dhcp(mac(lab, 2), tag=20)), {})
    lab.is_("its own, too soon", lab.deliver(5, new, {}), {})
    lab.is_("its own address", list(lab.deliver(5, dhcp(child, tag=20))), [2])
    lab.ask(5, 5)
    lab.is_("its own", list(lab.deliver(5, new)), [2])
    lab.is_("the parent's still", lab.deliver(5, old), {})
    lab.is_("a card that is there", lab.ask(11, 5, 2, int.from_bytes(mac(lab, 0), "big")), 0)


def private(lab, rng, rounds):
    """Machines with a private network have ratvisor and nobody else, without a card outside too."""
    lab.is_("a switch", lab.ask(1, 0, 7, 1), 1)
    lab.machine(0)
    lab.machine(1)
    lab.machine(2, ACCESS, 7, [10])
    for vm in (0, 1):
        own, router = bytes([10, 213, vm, 2]), bytes([10, 213, vm, 1])
        lab.send(vm, arp(mac(lab, vm), own, router))
        lab.send(vm, dhcp(mac(lab, vm)))
        lab.send(vm, frame_of(mac(lab, 1 - vm), mac(lab, vm), body_of(100)))
        lab.send(vm, arp(mac(lab, 2), own, router))            # not from its own card
        lab.send(vm, frame_of(ROUTER, mac(lab, vm), body_of(1501)))
        lab.send(vm, arp(mac(lab, vm), own, router).ljust(1518, b"\0"))     # too long without a tag
    lab.run()
    for vm in (0, 1):
        got = [f for f in lab.got(vm) if f[12:14] != b"\x86\xdd"]
        lab.is_("two answers", [f[12:14].hex() for f in got], ["0806", "0800"])
        lab.is_("from ratvisor to it", [(f[:6], f[6:12]) for f in got][0], (mac(lab, vm), ROUTER))
        lab.is_("its own address", got[1][58:62], bytes([10, 213, vm, 2]))
    lab.is_("not to the switch", lab.got(2), [])
    lab.is_("nor from it", lab.deliver(2, arp(mac(lab, 2), bytes([10, 213, 2, 2]), bytes([10, 213, 2, 1])), {}), {})
    lab.machine(3, ACCESS, 7, [10])
    lab.is_("the switch works beside a private machine 0", list(lab.deliver(2, frame_of(MANY, mac(lab, 2), body_of(60)))), [3])


def beside(lab, rng, rounds):
    """A private machine is served beside a machine 0 that is at a switch."""
    three(lab)
    lab.machine(5)
    lab.send(5, arp(mac(lab, 5), bytes([10, 213, 5, 2]), bytes([10, 213, 5, 1])))
    lab.run()
    lab.is_("an answer", [f[12:14].hex() for f in lab.got(5) if f[12:14] != b"\x86\xdd"], ["0806"])
    lab.is_("and nobody else hears it", [lab.got(vm) for vm in range(3)], [[], [], []])


def outside(lab, rng, rounds):
    """With the firmware's card and an uplink that nobody opened, nothing of the switches goes outside."""
    three(lab)
    lab.is_("an uplink", lab.ask(12, 0, ACCESS, 7, [10]), 1)
    lab.ask(106, 0, 0x010203040502)
    before = lab.run()
    lab.is_("ratvisor's own questions are short", max(map(len, before), default=0) <= 342, True)
    for vm, tag in ((0, None), (1, None), (2, 10)):
        for to in (MANY, bytes.fromhex("02aabbccddee"), ROUTER):
            lab.send(vm, frame_of(to, mac(lab, vm), body_of(1400), tag=tag))
    lab.is_("nothing goes outside", [len(f) for f in lab.run() if len(f) > 342], [])


def refused(lab, rng, rounds):
    """What is no graph is refused, and changes nothing."""
    three(lab)
    for mode, switch, vlans in ((ACCESS, 7, []), (ACCESS, 7, [10, 20]), (ACCESS, 8, [10]), (ACCESS, 0, [10]), (ACCESS, 7, [0]),
                                (ACCESS, 7, [4095]), (TRUNK, 7, []), (TRUNK, 7, [10, 10]), (TRUNK, 7, [10, 4095]), (4, 7, [10]),
                                (PRIVATE, 7, [])):
        lab.plug(1, mode, switch, vlans, works=0)
    lab.is_("a switch twice", lab.ask(1, 0, 7, 1), 0)
    lab.is_("as before", len(lab.deliver(0, frame_of(MANY, mac(lab, 0), body_of(60)))), 2)


def anything(lab, rng, rounds):
    """Any ports, and any frames, right and wrong."""
    lab.is_("a switch", lab.ask(1, 0, 7, 1), 1)
    lab.is_("another", lab.ask(1, 0, 9, 2), 1)
    vlans = [1, 10, 20, 4094]
    for vm in range(8):
        if rng.random() < 0.5:
            lab.machine(vm, ACCESS, rng.choice((7, 9)), [rng.choice(vlans)])
        else:
            lab.machine(vm, TRUNK, rng.choice((7, 9)), rng.sample(vlans, rng.randint(1, 4)))
    passed = 0
    for n in range(rounds):
        vm = rng.randrange(8)
        trunk = (lab.ports[vm]["mode"] == TRUNK) != (rng.random() < 0.05)
        to = MANY if rng.random() < 0.3 else mac(lab, rng.randrange(8))
        source = mac(lab, vm if rng.random() < 0.95 else rng.randrange(8))
        size = rng.choice((0, 1, 2, 46, rng.randrange(1500), 1499, 1500, 1501, 1504))
        tag = rng.choice(vlans + [2, 0]) + (rng.randrange(16) << 12) if trunk else None
        kind = rng.choice((0x0800, 0x0806, 0x86dd, 46, 0x8100 if rng.random() < 0.1 else 0x0800))
        frame = frame_of(to, source, bytes(rng.randrange(256) for _ in range(size)), kind, tag)
        if rng.random() < 0.03:
            frame = frame[:rng.randrange(20)]
        passed += bool(lab.deliver(vm, frame))
    lab.is_("some of them go on", passed > rounds // 10, True)


# ---- What is typed: the reasons, and the words for a guest. The numbers are rv_switch's.

(DONE, UNKNOWN_SWITCH, SWITCH_EXISTS, SWITCH_IN_USE, BAD_VLANS, NEEDS_UNMANAGED, NO_GATEWAY_SLOT, BAD_ADDRESS, OVERLAPS, STOP_FIRST,
 FORWARDS_FIRST, PORT_TAKEN, NO_NAT, UPLINK_IN_USE, NAT_FIRST, STOP_ALL_FIRST, UNAVAILABLE, NEEDS_DIRECT, NO_SWITCH_SLOT, GATEWAY_EXISTS,
 NO_SUCH_GATEWAY, NO_SUCH_UPLINK, BAD_PORT, NO_FORWARD_SLOT, REFUSED, SEALED) = range(26)
LOCAL, ROUTE, NAT, BOTH = range(4)


def ip(text):
    return int.from_bytes(bytes(map(int, text.split("."))), "big")


def segment(lab, switch, vlan, address, mode, runs=0):
    return lab.ask(16, 0, mode, switch + (runs << 16), [vlan, ip(address)])


def edits(lab, rng, rounds):
    """Every reason for which a change is refused, at its bound."""
    def port(vm, mode, switch=0, vlans=(), runs=0):
        return lab.ask(15, vm, mode + 256 * len(vlans), switch + (runs << 16), vlans)

    def uplink(mode, switch, vlans, runs=0):
        return lab.ask(18, 0, mode + 256 * len(vlans), switch + (runs << 16), vlans)

    for vm in range(6):
        lab.machine(vm)
    lab.is_("eight switches", [lab.ask(13, 0, 10 + n, 100 + n) for n in range(8)], [DONE] * 8)
    lab.is_("a ninth", lab.ask(13, 0, 30, 130), NO_SWITCH_SLOT)
    lab.is_("a name twice", lab.ask(13, 0, 30, 100), SWITCH_EXISTS)
    lab.is_("no switch", lab.ask(14, 0, 99), UNKNOWN_SWITCH)
    lab.is_("taken away", lab.ask(14, 0, 17), DONE)
    lab.is_("access", port(0, ACCESS, 10, [10]), DONE)
    lab.is_("trunk", port(1, TRUNK, 10, [20, 30]), DONE)
    lab.is_("eight VLANs", port(2, TRUNK, 11, list(range(4087, 4095))), DONE)
    for what, got, want in (
            ("a switch that is used", lab.ask(14, 0, 10), SWITCH_IN_USE), ("an unknown switch", port(3, ACCESS, 99, [1]), UNKNOWN_SWITCH),
            ("VLAN 0", port(3, ACCESS, 10, [0]), BAD_VLANS), ("VLAN 4095", port(3, ACCESS, 10, [4095]), BAD_VLANS),
            ("a VLAN twice", port(3, TRUNK, 10, [7, 7]), BAD_VLANS), ("no VLAN", port(3, TRUNK, 10, []), BAD_VLANS),
            ("a running machine", port(3, ACCESS, 10, [10], runs=8), STOP_FIRST), ("back to private", port(3, PRIVATE, runs=8), STOP_FIRST)):
        lab.is_(what, got, want)
    for address, want in (("10.40.10.2", BAD_ADDRESS), ("11.0.0.1", BAD_ADDRESS), ("172.32.0.1", BAD_ADDRESS), ("192.169.0.1", BAD_ADDRESS),
                          ("10.213.9.1", OVERLAPS)):
        lab.is_(address, segment(lab, 10, 10, address, BOTH), want)
    lab.is_("a trunk has it", segment(lab, 10, 20, "10.40.20.1", LOCAL), NEEDS_UNMANAGED)
    lab.is_("a machine there runs", segment(lab, 10, 10, "10.40.10.1", BOTH, runs=1), STOP_FIRST)
    lab.is_("one elsewhere runs", segment(lab, 10, 10, "10.40.10.1", BOTH, runs=2), DONE)
    lab.is_("twice", segment(lab, 10, 10, "10.40.11.1", BOTH), GATEWAY_EXISTS)
    lab.is_("the network of another", segment(lab, 11, 10, "10.40.10.1", LOCAL), OVERLAPS)
    lab.is_("a trunk where ratvisor is the router", port(3, TRUNK, 10, [10, 40]), NEEDS_UNMANAGED)
    lab.is_("the uplink there", uplink(TRUNK, 10, [10]), NEEDS_UNMANAGED)
    lab.is_("the uplink beside a gateway to outside", uplink(ACCESS, 11, [5]), NAT_FIRST)
    lab.is_("a forward", lab.ask(20, 0, 2200, 22), DONE)
    lab.is_("the gateway has one behind it", lab.ask(17, 0, 10, 10), FORWARDS_FIRST)
    lab.is_("the port again", lab.ask(20, 4, 2200, 22), PORT_TAKEN)
    lab.is_("a trunk", lab.ask(20, 1, 2201, 22), NO_NAT)
    for bad in (0, 67, 68, 40000, 65536):
        lab.is_(f"port {bad}", lab.ask(20, 4, bad, 22), BAD_PORT)
    lab.is_("the machine's port 0", lab.ask(20, 4, 2202, 0), BAD_PORT)
    lab.is_("the machine's port 65536", lab.ask(20, 4, 2202, 65536), BAD_PORT)
    lab.is_("64 forwards", [lab.ask(20, 4, 3000 + n, 22) for n in range(64)], [DONE] * 63 + [NO_FORWARD_SLOT])
    lab.ask(23, 4)
    lab.is_("taken away", lab.ask(21, 0, 2200), DONE)
    lab.is_("not there", lab.ask(21, 0, 2200), BAD_PORT)
    lab.is_("a machine there runs", lab.ask(17, 0, 10, 10 + (1 << 16)), STOP_FIRST)
    lab.is_("the gateway", lab.ask(17, 0, 10, 10), DONE)
    lab.is_("no gateway", lab.ask(17, 0, 10, 10), NO_SUCH_GATEWAY)
    lab.is_("sixteen", [segment(lab, 12, 100 + n, f"192.168.{n}.1", ROUTE) for n in range(17)], [DONE] * 16 + [NO_GATEWAY_SLOT])
    lab.is_("a gateway without a port", lab.ask(14, 0, 12), SWITCH_IN_USE)
    for sealed, want, mode in ((1 << 1, SEALED, TRUNK), (1 << 2, DONE, 1)):
        lab.is_("the cable of one that is saved, or of another", (lab.ask(24, 1, sealed), lab.ask(39, 1, 0, 12)), (want, mode))
    lab.is_("machines run", uplink(ACCESS, 11, [5], runs=4), STOP_ALL_FIRST)
    lab.is_("the uplink", uplink(ACCESS, 11, [5]), DONE)
    lab.is_("another", uplink(ACCESS, 10, [6]), UPLINK_IN_USE)
    lab.is_("a gateway on the wire", segment(lab, 11, 5, "10.1.1.1", LOCAL), NEEDS_UNMANAGED)
    lab.is_("a forward beside it", lab.ask(20, 4, 2200, 22), UPLINK_IN_USE)
    lab.is_("not while they run", lab.ask(19, 0, 0, 1 << 16), STOP_ALL_FIRST)
    lab.is_("no uplink", [lab.ask(19), lab.ask(19)], [DONE, NO_SUCH_UPLINK])
    lab.ask(25, 0, 0, 0, [ip("10.7.3.9"), ip("255.255.0.0"), ip("10.7.0.1"), 1, 0])
    lab.ask(17, 0, 100, 12)
    lab.is_("the network outside", [segment(lab, 13, 9, a, LOCAL) for a in ("10.7.200.1", "10.8.200.1")], [OVERLAPS, DONE])


def typed(lab, rng, rounds):
    """What the parsers take, wherever it is in the line."""
    for before, behind in ((b"", b""), (b"x 9", b" 7"), (b"1", b"2,3")):
        for text, want in ((b"1", 1), (b"4094", 4094), (b"0", 0), (b"4095", 0), (b"01", 0), (b"", 0), (b"-1", 0), (b"1a", 0), (b"1:", 0), (b"1/", 0), (b" 1", 0), (b"99999999999999999999999", 0)):
            lab.is_(f"VLAN {text}", lab.text(0, text, before, behind), want)
        for text, want in ((b"10", [10]), (b"10,20", [10, 20]), (b"1,2,3,4,5,6,7,8", [1, 2, 3, 4, 5, 6, 7, 8]), (b"1,2,3,4,5,6,7,8,9", []), (b"10,", []),
                           (b",10", []), (b"10,,20", []), (b"10,10", []), (b"10, 20", []), (b"10,4095", []), (b"", [])):
            number = len(want)
            for v in (want + [0] * 4)[:4]:
                number = number * 4096 + v
            lab.is_(f"VLANs {text}", lab.text(1, text, before, behind), number)
        for text, want in ((b"10.40.10.1/24", ip("10.40.10.1")), (b"255.255.255.255/24", 2**32 - 1), (b"10.40.10.1/23", 0), (b"10.40.10.1", 0), (b"10.40.10/24", 0),
                           (b"10.40.10.1.1/24", 0), (b"10.40.10.256/24", 0), (b"10.40.010.1/24", 0), (b"10..10.1/24", 0), (b"/24", 0), (b"24", 0), (b"", 0)):
            lab.is_(f"network {text}", lab.text(2, text, before, behind), want)


def told(lab, rng, rounds):
    """What a guest is to be told of its port."""
    three(lab)
    lab.machine(3)
    lab.machine(4)
    lab.is_("unplugged", lab.ask(24, 4), DONE)
    for vm in range(3):
        lab.ask(6, vm)
    lab.is_("a gateway", segment(lab, 9, 5, "10.40.10.1", BOTH), DONE)
    lab.is_("one that leads nowhere", segment(lab, 9, 6, "10.40.11.1", LOCAL), DONE)
    lab.is_("at the first", lab.ask(15, 1, ACCESS + 256, 9, [5]), DONE)
    lab.is_("at the second", lab.ask(15, 0, ACCESS + 256, 9, [6]), DONE)
    for vm, link, port, net, vlans in (
            (0, 1, 0x102, 1480, [6 + (2 << 16), ip("10.40.11.2"), 24, ip("10.40.11.1")]),
            (1, 1, 0x102, 1480 + (ip("10.40.10.1") << 32), [5 + (2 << 16), ip("10.40.10.3"), 24, ip("10.40.10.1")]),
            (2, 1, 0x203, 0, [10, 0, 0, 0, 20, 0, 0, 0]),
            (3, 1, 0, 1480 + (ip("10.213.3.1") << 32), [1 << 16, ip("10.213.3.2"), 24, ip("10.213.3.1")]),
            (4, 2, 1, 0, [])):
        lab.is_(f"machine {vm}", [lab.ask(27, vm, n) for n in range(32)], vlans + [0] * (32 - len(vlans)))
        lab.is_(f"its link, port, network and card", [lab.ask(27, vm, 32 + n) for n in range(4)], [link, port, net, int.from_bytes(mac(lab, vm), "little")])


# ---- Forwards.

def packet(source, to, protocol, ports, body=b"", ttl=64, more=0, options=b""):
    """An IPv4 packet of UDP or TCP, with right checksums."""
    def total(data):
        data += b"\0" * (len(data) % 2)
        n = sum(struct.unpack(f">{len(data) // 2}H", data))
        while n >> 16:
            n = (n & 0xffff) + (n >> 16)
        return 0xffff - n
    source, to = ip(source).to_bytes(4, "big"), ip(to).to_bytes(4, "big")
    if protocol == 17:
        inner = struct.pack(">HHHH", *ports, 8 + len(body), 0) + body
        inner = inner[:6] + (total(source + to + struct.pack(">HH", 17, len(inner)) + inner) or 0xffff).to_bytes(2, "big") + inner[8:]
    elif protocol == 6:
        inner = struct.pack(">HHIIBBHHH", *ports, 1, 0, 0x50, 2, 1000, 0, 0) + body
        inner = inner[:16] + total(source + to + struct.pack(">HH", 6, len(inner)) + inner).to_bytes(2, "big") + inner[18:]
    else:
        inner = struct.pack(">BBHHH", ports[0], 0, 0, 7, ports[1]) + body
        inner = inner[:2] + total(inner).to_bytes(2, "big") + inner[4:]
    head = struct.pack(">BBHHHBBH", 0x45 + len(options) // 4, 0, 20 + len(options) + len(inner), 1, more, ttl, protocol, 0) + source + to + options
    return head[:10] + total(head).to_bytes(2, "big") + head[12:] + inner


WIRE = bytes.fromhex("0202030405aa")                             # the router outside
CARD = bytes.fromhex("020504030201")                             # ratvisor's own, as `rv_mac` has it


def with_outside(lab):
    lab.ask(106, 0, int.from_bytes(CARD, "little"))
    lab.ask(25, 0, 0, 0, [ip("192.0.2.9"), ip("255.255.255.0"), ip("192.0.2.1"), int.from_bytes(WIRE, "big"), ip("192.0.2.1")])
    lab.run()


def ipv4(frames):
    return [f for f in frames if f[12:14] == b"\x08\0"]


def held_place(lab, rng, rounds):
    """Whose start was not finished has no network, whoever would open its gate, until the place is given back; and its forwards stay."""
    three(lab)
    lab.machine(5)
    with_outside(lab)
    hello = frame_of(MANY, mac(lab, 1), body_of(90))
    lab.is_("a forward", lab.ask(20, 5, 2200, 22), DONE)
    peer = frame_of(CARD, WIRE, packet("192.0.2.1", "192.0.2.9", 6, (5555, 2200), b"hello"))
    for how in (40, 42):
        lab.is_("before", len(lab.deliver(1, hello)), 2)
        lab.turn(peer)
        lab.is_("the forward leads in", len(ipv4(lab.got(5))), 1)
        for vm in (1, 5):
            lab.ask(how, vm)
        for fresh in (0, 1):
            for vm in (1, 5):
                lab.ask(4, vm, fresh)
                lab.is_("let in, and shut", (lab.ask(8, vm), lab.ask(5, vm)), (SHUT, 0))
            lab.is_("nothing from it", lab.deliver(1, hello, {}), {})
            lab.is_("nothing to it", list(lab.deliver(0, frame_of(MANY, mac(lab, 0), body_of(90)), {2: frame_of(MANY, mac(lab, 0), body_of(90), tag=10)})), [2])
            lab.turn(peer)
            lab.is_("nor from outside", len(ipv4(lab.got(5))), 0)
        for vm in (1, 5):
            lab.is_("given back", lab.ask(41, vm), 0)
            lab.is_("and still shut", lab.ask(8, vm), SHUT)
            lab.ask(4, vm)


def forwards(lab, rng, rounds):
    """A forward outlasts a stop, and is open only while its machine runs, for the port that it was made for."""
    lab.machine(0)
    lab.machine(5)
    with_outside(lab)
    lab.is_("made", lab.ask(20, 5, 2200, 22), DONE)

    def tries(want, what, vm=5, port=2200):
        for protocol in (6, 17):
            lab.turn(frame_of(CARD, WIRE, packet("192.0.2.77", "192.0.2.9", protocol, (5555, port), b"hello")))
            got = ipv4(lab.got(vm))
            lab.is_(what, len(got), int(want))
            if got:
                inner = got[0][34:]
                lab.is_("for it, and from outside", (got[0][:12], got[0][26:34], inner[2:4]),
                        (mac(lab, vm) + ROUTER, ip("192.0.2.77").to_bytes(4, "big") + bytes([10, 213, vm, 2]), b"\0\x16"))
            lab.room(vm, len(got))

    tries(True, "while it runs")
    lab.ask(6, 5)
    tries(False, "stopped")
    lab.ask(4, 5)
    tries(True, "started again")
    lab.ask(7, 5, 0, 9)
    tries(False, "another owner of the place")
    lab.ask(4, 5)
    tries(True, "and that one is let in")
    binding = lab.ask(26, 5)
    lab.is_("unplugged", lab.ask(24, 5), DONE)
    tries(False, "unplugged")
    lab.ask(4, 5)
    tries(False, "and let in")
    lab.is_("private again", lab.ask(15, 5, PRIVATE), DONE)
    lab.ask(4, 5)
    tries(False, "another binding, though the forward was not forgotten")
    lab.is_("nothing is made for a port before all is made anew", lab.ask(22, 5, 2300 + (lab.ask(26, 5) << 16), 22), REFUSED)
    lab.is_("all anew", lab.ask(29), DONE)
    lab.is_("from the drive, of the old binding", lab.ask(22, 5, 2300 + (binding << 16), 22), REFUSED)
    lab.is_("and of this one", lab.ask(22, 5, 2300 + (lab.ask(26, 5) << 16), 22), DONE)
    lab.is_("from a port that is one's already", lab.ask(22, 5, 2300 + (lab.ask(26, 5) << 16), 23), PORT_TAKEN)
    tries(True, "the new one", port=2300)
    tries(False, "the old one is gone")
    lab.is_("taken away", lab.ask(21, 0, 2300), DONE)
    tries(False, "after that", port=2300)


def answered_from(frames):
    """The ports of what goes outside: from which, and to which."""
    return [struct.unpack(">HH", f[34:38]) for f in ipv4(frames)]


def two_ways(lab, rng, rounds):
    """Two ports outside lead to the same port of a machine: each peer has its answer from the port that it spoke to."""
    lab.machine(2)
    lab.machine(5)
    with_outside(lab)
    peer = "192.0.2.1"
    comes = lambda protocol, there, port, source=peer: lab.turn(frame_of(CARD, WIRE, packet(source, "192.0.2.9", protocol, (there, port), b"hello")))
    def answer(protocol, there, inner=22, vm=2):
        lab.room(vm, len(lab.got(vm)))
        lab.send(vm, frame_of(ROUTER, mac(lab, vm), packet(f"10.213.{vm}.2", peer, protocol, (inner, there), b"answer")))
        return answered_from(lab.run())

    for port in (2200, 2201):
        lab.is_(f"forward {port}", lab.ask(20, 2, port, 22), DONE)
    for protocol in (6, 17):
        for there, port in ((5555, 2200), (5556, 2201), (5557, 2201), (5558, 2200)):
            comes(protocol, there, port)
            lab.is_(f"{protocol} from {there} comes in at {port}", len(ipv4(lab.got(2))), 1)
        for there, port in ((5556, 2201), (5555, 2200), (5558, 2200), (5557, 2201)):
            lab.is_(f"{protocol} to {there} goes from {port}", answer(protocol, there), [(port, there)])
        # The same peer's port at the other way in: the machine could not tell the two apart, so the second is not led in.
        comes(protocol, 5555, 2201)
        lab.is_(f"{protocol}: one that the machine could not tell from another", len(ipv4(lab.got(2))), 0)
        lab.is_("the first goes on", answer(protocol, 5555), [(2200, 5555)])
        # What the machine begins itself is from neither port, so no answer to it is taken for a peer's.
        first = answer(protocol, 7000)
        lab.is_("what it begins itself", [(p >= 40000, there) for p, there in first], [(True, 7000)])
    # Stopped and started again, both lead there, and nothing of before is known.
    lab.ask(6, 2)
    comes(6, 5555, 2200)
    lab.is_("stopped", len(ipv4(lab.got(2))), 0)
    lab.ask(4, 2)
    for there, port in ((5555, 2201), (5556, 2200)):
        comes(6, there, port)
        lab.is_(f"again from {there} at {port}", len(ipv4(lab.got(2))), 1)
        lab.is_("and its answer", answer(6, there), [(port, there)])
    # One is taken away: its peer gets no answer from the other, and the other's goes on.
    lab.is_("unforward", lab.ask(21, 0, 2201), DONE)
    lab.is_("no answer from another port", answer(6, 5555), [])
    lab.is_("the other", answer(6, 5556), [(2200, 5556)])
    comes(6, 5555, 2201)
    lab.is_("it leads nowhere", len(ipv4(lab.got(2))), 0)
    # Read again from the drive, in the other order.
    lab.is_("away", lab.ask(21, 0, 2200), DONE)
    binding = lab.ask(26, 2) << 16
    lab.ask(29)
    for port in (2201, 2200):
        lab.is_(f"{port} is back", lab.ask(22, 2, port + binding, 22), DONE)
    for there, port in ((5560, 2200), (5561, 2201)):
        comes(17, there, port)
        lab.is_("after that", (len(ipv4(lab.got(2))), answer(17, there)), (1, [(port, there)]))
    # One port of its own, and another machine's same port, are nobody else's.
    lab.is_("another machine's", lab.ask(20, 5, 2205, 22), DONE)
    comes(6, 5560, 2205)
    lab.is_("that one's", len(ipv4(lab.got(5))), 1)
    lab.is_("from its port", answer(6, 5560, vm=5), [(2205, 5560)])


SIX_OUTSIDE, SIX_PEER, SIX_FAR = "2001:db8:0:1::9", "2001:db8:0:1::1", "2001:db8:0:2::1"


def six(text):
    return ipaddress.IPv6Address(text).packed


def packet_six(source, to, protocol, ports, body=b"", flags=2):
    """An IPv6 packet of TCP or UDP, with right checksums."""
    if protocol == 6:
        inner, at = struct.pack(">HHIIBBHHH", *ports, 1, 0, 0x50, flags, 1000, 0, 0) + body, 16
    else:
        inner, at = struct.pack(">HHHH", *ports, 8 + len(body), 0) + body, 6
    right = checksum_six(six(source), six(to), protocol, inner)
    inner = inner[:at] + (right or 0xffff).to_bytes(2, "big") + inner[at + 2:]
    return struct.pack(">IHBB", 6 << 28, len(inner), protocol, 64) + six(source) + six(to) + inner


def checksum_six(source, to, protocol, inner):
    data = source + to + struct.pack(">II", len(inner), protocol) + inner + b"\0" * (len(inner) % 2)
    n = sum(struct.unpack(f">{len(data) // 2}H", data))
    while n >> 16:
        n = (n & 0xffff) + (n >> 16)
    return 0xffff - n


def ipv6(frames):
    """What there is of TCP and UDP over IPv6; and each of it has the right checksum."""
    found = [f for f in frames if f[12:14] == b"\x86\xdd" and f[20] in (6, 17)]
    for f in found:
        if checksum_six(f[22:38], f[38:54], f[20], f[54:54 + int.from_bytes(f[18:20], "big")]):
            raise Wrong(f"a wrong checksum: {f.hex()}")
    return found


def two_ways_six(lab, rng, rounds):
    """As `two_ways`, over IPv6: a peer has its answer from the port that it spoke to, whether one way leads there or two."""
    lab.machine(2)
    lab.machine(5)
    with_outside(lab)
    def linked(*machines):
        for vm in machines:
            lab.ask(43, vm, vm, 0, [int.from_bytes(six(a)[i:i + 8], "big") for a in (SIX_OUTSIDE, "fe80::1") for i in (0, 8)])
    def rest():
        lab.run()
        for vm in (2, 5):
            lab.room(vm, len(lab.got(vm)))
    def comes(protocol, there, port, source=SIX_PEER, vm=2):
        """How many of one packet a machine gets, whose bytes are looked at."""
        body = b"" if protocol == 6 else b"hello"
        lab.turn(frame_of(CARD, WIRE, packet_six(source, SIX_OUTSIDE, protocol, (there, port), body), kind=0x86dd))
        got = {v: lab.got(v) for v in (2, 5)}
        for v in got:
            lab.room(v, len(got[v]))
        mine = ipv6(got[vm])
        lab.is_("nobody else has it", ipv6(got[7 - vm]), [])
        for f in mine:
            lab.is_("for it, and from outside", (f[:12], f[20], f[22:54], f[54:58]),
                    (mac(lab, vm) + ROUTER, protocol, six(source) + six(f"fd05:403:201:{vm}::{vm}"), struct.pack(">HH", there, 22)))
        return len(mine)
    def answer(protocol, there, inner=22, vm=2):
        """The ports of what goes outside for a machine's answer."""
        body = b"" if protocol == 6 else b"answer"
        lab.send(vm, frame_of(ROUTER, mac(lab, vm), packet_six(f"fd05:403:201:{vm}::{vm}", SIX_PEER, protocol, (inner, there), body, flags=0x12), kind=0x86dd))
        out = ipv6(lab.run())
        for f in out:
            lab.is_("from ratvisor's address to the peer", (f[:12], f[20], f[22:54]), (WIRE + CARD, protocol, six(SIX_OUTSIDE) + six(SIX_PEER)))
        return [struct.unpack(">HH", f[54:58]) for f in out]

    linked(2, 5)
    rest()
    lab.is_("one forward", lab.ask(20, 2, 2200, 22), DONE)
    for protocol in (6, 17):
        lab.is_(f"{protocol} at the only way", (comes(protocol, 5550, 2200), answer(protocol, 5550)), (1, [(2200, 5550)]))
    lab.is_("and another", lab.ask(20, 2, 2201, 22), DONE)
    for protocol in (6, 17):
        lab.is_(f"{protocol}: the first of before goes on", answer(protocol, 5550), [(2200, 5550)])
        for there, port in ((5555, 2200), (5556, 2201), (5557, 2201), (5558, 2200)):
            lab.is_(f"{protocol} from {there} comes in at {port}", comes(protocol, there, port), 1)
        for there, port in ((5556, 2201), (5555, 2200), (5558, 2200), (5557, 2201)):
            lab.is_(f"{protocol} to {there} goes from {port}", answer(protocol, there), [(port, there)])
        # The same peer's port at the other way in: the machine could not tell the two apart, so the second is not led in.
        lab.is_(f"{protocol}: one that the machine could not tell from another", comes(protocol, 5555, 2201), 0)
        lab.is_("the first comes in still", comes(protocol, 5555, 2200), 1)
        lab.is_("and goes on", answer(protocol, 5555), [(2200, 5555)])
        lab.is_("not from another link", comes(protocol, 5559, 2200, source=SIX_FAR), 0)
        # What the machine begins itself is from neither port, so no answer to it is taken for a peer's.
        lab.is_("what it begins itself", [(p >= 40000, there) for p, there in answer(protocol, 7000)], [(True, 7000)])
    # Stopped and started again, both lead there, and nothing of before is known.
    lab.ask(6, 2)
    lab.is_("stopped", comes(6, 5555, 2200), 0)
    lab.ask(4, 2)
    linked(2, 5)
    rest()
    for protocol in (6, 17):
        for there, port in ((5555, 2201), (5556, 2200)):
            lab.is_(f"{protocol} again from {there} at {port}", (comes(protocol, there, port), answer(protocol, there)), (1, [(port, there)]))
    # One is taken away, also while a peer waits: that one gets no answer from the other, and the other's goes on.
    for protocol in (6, 17):
        lab.is_("one more waits", comes(protocol, 5570, 2201), 1)
    lab.is_("unforward", lab.ask(21, 0, 2201), DONE)
    for protocol in (6, 17):
        lab.is_(f"{protocol}: no answer from another port", (answer(protocol, 5570), answer(protocol, 5555)), ([], []))
        lab.is_("the other", answer(protocol, 5556), [(2200, 5556)])
        lab.is_("it leads nowhere", comes(protocol, 5555, 2201), 0)
    # Read again from the drive, in the other order.
    lab.is_("away", lab.ask(21, 0, 2200), DONE)
    binding = lab.ask(26, 2) << 16
    lab.ask(29)
    for port in (2201, 2200):
        lab.is_(f"{port} is back", lab.ask(22, 2, port + binding, 22), DONE)
    for protocol in (6, 17):
        for there, port in ((5560, 2200), (5561, 2201)):
            lab.is_(f"{protocol} after that", (comes(protocol, there, port), answer(protocol, there)), (1, [(port, there)]))
    # One port of its own, and another machine's same port, are nobody else's.
    lab.is_("another machine's", lab.ask(20, 5, 2205, 22), DONE)
    for protocol in (6, 17):
        lab.is_("that one's, from its port", (comes(protocol, 5560, 2205, vm=5), answer(protocol, 5560, vm=5)), (1, [(2205, 5560)]))
        lab.is_("and the first's stays", answer(protocol, 5560), [(2200, 5560)])


def many_ways(lab, rng, rounds):
    """More peers than there are places for connections, at two ways in: none ever has an answer from the wrong port, and no connection that a
    machine opened itself is lost for them."""
    lab.machine(2, room=64)
    with_outside(lab)
    for port in (2200, 2201):
        lab.is_(f"forward {port}", lab.ask(20, 2, port, 22), DONE)
    lab.send(2, frame_of(ROUTER, mac(lab, 2), packet("10.213.2.2", "192.0.2.1", 17, (4000, 123), b"question")))
    own = answered_from(lab.run())[0][0]
    came = 0
    for n in range(4500):
        there, port = 1024 + n, 2200 + n % 2
        lab.turn(frame_of(CARD, WIRE, packet("192.0.2.1", "192.0.2.9", 17, (there, port), b"hello")))
        got = len(ipv4(lab.got(2)))
        lab.room(2, 64 - lab.ask(110, 2))
        came += got
        if got and n % 9 == 0:
            lab.send(2, frame_of(ROUTER, mac(lab, 2), packet("10.213.2.2", "192.0.2.1", 17, (22, there), b"answer")))
            lab.is_(f"peer {there}", answered_from(lab.run()), [(port, there)])
    lab.is_("most were led in", came > 4000, True)
    lab.turn(frame_of(CARD, WIRE, packet("192.0.2.1", "192.0.2.9", 17, (123, own), b"answer")))
    lab.is_("its own connection", len(ipv4(lab.got(2))), 1)


def waiting(lab, protocol, long_):
    """A peer waits for its answer while others want the 16 places that its note may have: none of them gets that one, so the answer leaves by the
    way that it came by, or not at all."""
    lab.machine(2, room=200)
    with_outside(lab)
    outside, first, others = ("2001:db8:0:1::9", "2001:db8:0:1::1", "2001:db8:0:1::8") if long_ else ("192.0.2.9", "192.0.2.1", "192.0.2.8")
    own = "fd05:403:201:2::2" if long_ else "10.213.2.2"
    kind, at, found = (0x86dd, 54, ipv6) if long_ else (0x0800, 34, ipv4)
    said = b"" if protocol == 6 else b"hello"
    now = 1000
    def comes(there, port, source=first):
        """How many a machine gets of a request; and it sees whom it is from."""
        make = packet_six if long_ else packet
        lab.turn(frame_of(CARD, WIRE, make(source, outside, protocol, (there, port), said), kind=kind))
        got = found(lab.got(2))
        lab.room(2, 200 - lab.ask(110, 2))
        for f in got:
            there_ = f[22:38] if long_ else f[26:30]
            want = six(source) if long_ else ip(source).to_bytes(4, "big")
            lab.is_("whom it is from, and for which port", (there_, f[at:at + 4]), (want, struct.pack(">HH", there, 22)))
        return len(got)
    def sends(inner, there):
        """The ports of what goes outside when the machine sends to the first peer."""
        body = packet_six(own, first, protocol, (inner, there), said, flags=0x12) if long_ else packet(own, first, protocol, (inner, there), said)
        lab.send(2, frame_of(ROUTER, mac(lab, 2), body, kind=kind))
        return [struct.unpack(">HH", f[at:at + 4]) for f in found(lab.run())]
    def anew(*ports):
        """The machine starts again, with these ways in, and no connection is left."""
        nonlocal now
        now += 100000
        lab.ask(116, 0, now)
        for port in (2200, 2201):
            lab.ask(21, 0, port)
        lab.ask(6, 2)
        lab.ask(4, 2)
        if long_:
            lab.ask(43, 2, 2, 0, [int.from_bytes(six(a)[i:i + 8], "big") for a in (outside, "fe80::1") for i in (0, 8)])
        else:
            lab.ask(25, 0, 0, 0, [ip("192.0.2.9"), ip("255.255.255.0"), ip("192.0.2.1"), int.from_bytes(WIRE, "big"), ip("192.0.2.1")])
        for port in ports:
            lab.is_(f"forward {port}", lab.ask(20, 2, port, 22), DONE)
        lab.run()
        lab.got(2)
        lab.room(2, 200 - lab.ask(110, 2))
    # The next peer's ports, and the machine's own, whose places are the first peer's too.
    other = lambda n: 1999 + 4096 * n
    inner = lambda n: (2580 if long_ else 2582) + 4096 * n
    def fill(incoming, opened):
        """The first peer comes, and then so many others, and so many connections of the machine's own. The result is how many had a place."""
        lab.is_("the first comes in", comes(2000, 2201), 1)
        came = sum(comes(other(n), 2201, others) for n in range(incoming))
        went = [sends(inner(n), 2000) for n in range(opened)]
        lab.is_("its own have ports of its own", all(p >= 40000 for f in went for p, _ in f), True)
        return came, sum(len(f) for f in went)

    for incoming, opened, fits in ((15, 0, (15, 0)), (16, 0, (15, 0)), (14, 1, (14, 1)), (15, 1, (15, 0)), (0, 15, (0, 15)), (3, 16, (3, 16))):
        what = f"{incoming} others and {opened} of its own"
        for then in ("both", "one", "again"):
            anew(2200, 2201)
            had = fill(incoming, opened)
            lab.is_(f"{what}: those that had a place", had, fits)
            if then == "one":
                lab.is_("unforward", lab.ask(21, 0, 2201), DONE)
                lab.is_(f"{what}: no answer by the other way", sends(22, 2000), [])
                continue
            if then == "again":
                lab.is_(f"{what}: the same peer at the other way", comes(2000, 2200), 0)
            lab.is_(f"{what}: the answer goes from where it came to", sends(22, 2000), [(2201, 2000)])
            if incoming:
                lab.is_(f"{what}: a later one's too", len(sends(22, 2000)), 1)
    # The time that a note is kept for, from when it was last used.
    for after, had in ((0, 0), (1, 0), (119, 0), (120, 1), (121, 1)):
        anew(2200, 2201)
        fill(15, 0)
        lab.ask(116, 0, now + after)
        lab.is_(f"one more after {after} s", comes(other(15), 2201, others), had)
        lab.is_(f"the first peer by the other way after {after} s", comes(2000, 2200), had)
        lab.is_("and the answer", sends(22, 2000), [(2200 if had else 2201, 2000)])
    # A machine's own that begins when all 16 are of peers waits as long.
    anew(2200, 2201)
    fill(15, 0)
    for after, had in ((0, 0), (119, 0), (120, 1)):
        lab.ask(116, 0, now + after)
        lab.is_(f"its own after {after} s", len(sends(inner(0), 2000)), had)
    # Only one way leads there, and the machine's own connections have all 16 places: what cannot be noted is not led in, for another way may come.
    for opened, had in ((16, 0), (15, 1)):
        anew(2201)
        comes(1234, 2201)
        lab.is_("all of its own", sum(len(sends(inner(n), 2000)) for n in range(opened)), opened)
        lab.is_(f"after {opened} of its own", comes(2000, 2201), had)
        lab.is_("another way", lab.ask(20, 2, 2200, 22), DONE)
        lab.is_("instead", lab.ask(21, 0, 2201), DONE)
        if had:
            lab.is_("the answer is not from the other way", sends(22, 2000), [])


def waiting_tcp(lab, rng, rounds):
    waiting(lab, 6, False)


def waiting_udp(lab, rng, rounds):
    waiting(lab, 17, False)


def waiting_tcp_six(lab, rng, rounds):
    waiting(lab, 6, True)


def waiting_udp_six(lab, rng, rounds):
    waiting(lab, 17, True)


def pinged(lab, vm, own, gate):
    """Whether ratvisor answers a machine's ping."""
    lab.send(vm, frame_of(ROUTER, mac(lab, vm), packet(own, gate, 1, (8, 1), b"are you there")))
    lab.turn()
    return any(f[34] == 0 for f in ipv4(lab.got(vm)))


def full(lab, rng, rounds):
    """The card takes nothing more: what is between machines and ratvisor goes on, in the private networks too."""
    lab.direct()
    lab.machine(5)
    lab.machine(6)
    with_outside(lab)
    out = lambda vm: frame_of(ROUTER, mac(lab, vm), packet(f"10.213.{vm}.2", "192.0.2.1", 17, (4000, 123), b"question"))
    lab.ask(114, 0, 1, 1)
    for n in range(100):
        lab.send(5, out(5))
        lab.turn()
        lab.room(5, len(lab.got(5)))
    taken = lab.ask(104, 5)
    lab.is_("the others wait in the machine, and are not lost at once", taken < 100, True)
    lab.is_("ratvisor answers another machine", pinged(lab, 6, "10.213.6.2", "10.213.6.1"), True)
    lab.send(6, dhcp(mac(lab, 6)))
    lab.turn()
    lab.is_("and gives it its address", len([f for f in ipv4(lab.got(6)) if f[34:38] == b"\0\x43\0\x44"]), 1)
    for n in range(600):
        lab.turn()
    lab.room(5, len(lab.got(5)))
    lab.is_("a card that never goes on holds up not even the one that sent", pinged(lab, 5, "10.213.5.2", "10.213.5.1"), True)


def pressed(lab, rng, rounds):
    """The firmware's card brings a frame each turn: the machines in segments with NAT have ratvisor and each other all the same, and get out."""
    net = routers(lab)
    with_outside(lab)
    noise = frame_of(CARD, WIRE, packet("198.51.100.99", "192.0.2.9", 17, (9, 9), b"noise"))
    for vm in (1, 2, 4):
        net.sends(vm, packet(net.address(vm), net.gateway(vm), 1, (8, 1), b"are you there"))
    for _ in range(3):
        lab.turn(noise)
    lab.is_("answers", {vm: len(f) for vm, f in net.heard().items()}, {1: 1, 2: 1, 4: 1})
    data = packet(net.address(1), net.address(0), 6, (4000, 22), b"abc")
    for _ in range(3):
        net.sends(1, data)
        lab.turn(noise)
    for _ in range(12):
        lab.turn(noise)
    lab.is_("led on", net.heard(), {0: [net.led(0, data)] * 3})
    went = 0
    for n in range(30):
        net.sends(2, packet(net.address(2), "198.51.100.7", 17, (4000 + n, 123), b"question"))
    for _ in range(300):
        went += len(ipv4([lab.turn(noise)[0]]))
    lab.is_("and out", went >= 25, True)


def offered(own, mask, router, number, kind=5):
    """DHCP's word to ratvisor."""
    ip4 = lambda text: ip(text).to_bytes(4, "big")
    options = bytes((53, 1, kind, 54, 4)) + ip4("192.0.2.1") + b"\1\4" + ip4(mask) + b"\3\4" + ip4(router) + b"\6\4" + ip4(router) + b"\xff"
    body = struct.pack(">BBBBIHH", 2, 1, 6, 0, number, 0, 0) + bytes(4) + ip4(own) + bytes(8) + CARD + bytes(202) + bytes.fromhex("63825363") + options
    return frame_of(CARD, WIRE, packet("192.0.2.1", own, 17, (67, 68), body))


def leases(lab, rng, rounds):
    """Ratvisor's address outside changes while more frames are there already: none of them goes by what was before."""
    lab.direct()
    net = routers(lab)
    far = "198.51.100.7"

    def outside(own, mask="255.255.255.0", then=None, router=None):
        router = router or own.rsplit(".", 1)[0] + ".1"
        lab.ask(25, 0, 0, 0, [ip(own), ip(mask), ip(router), int.from_bytes(WIRE, "big"), ip(router), ip(then or own), 77])

    def batch(*frames):
        for f in frames:
            lab.is_("the card has it", lab.ask(112, data=f), 1)
        lab.run()

    outside("192.0.2.9")
    lab.run()
    lab.is_("a forward", lab.ask(20, 2, 2200, 22), DONE)
    hello = lambda own, port=2200: frame_of(CARD, WIRE, packet(far, own, 6, (5555, port), b"hello"))
    batch(hello("192.0.2.9"))
    lab.is_("it leads in", list(net.heard()), [2])
    # The new address is in machine 2's own network: from the next frame on, that segment has no way outside.
    outside("192.0.2.9", then="10.40.30.200")
    batch(offered("10.40.30.200", "255.255.255.0", "10.40.30.254", 77), hello("10.40.30.200"))
    lab.is_("another network, which is machine 2's", net.heard(), {})
    # Only the mask changes, and the network outside is so large now that it has machine 2's in it.
    outside("10.40.77.9", then="10.40.77.9")
    lab.run()
    batch(hello("10.40.77.9"))
    lab.is_("it leads in again", list(net.heard()), [2])
    batch(offered("10.40.77.9", "255.255.0.0", "10.40.77.1", 77), hello("10.40.77.9"))
    lab.is_("another mask", net.heard(), {})
    # A connection is from the address that ratvisor had: with the next one it is over, for the very next frame.
    outside("192.0.2.9", then="192.0.2.19")
    lab.run()
    for change in ("another address", "another mask", "no address for a while"):
        net.sends(1, packet(net.address(1), far, 17, (4005, 123), b"question"))
        port = answered_from(lab.run())[0][0]
        own = "192.0.2.9"
        if change == "another address":
            own = "192.0.2.19"
            batch(offered(own, "255.255.255.0", "192.0.2.1", 77), frame_of(CARD, WIRE, packet(far, own, 17, (123, port), b"late")))
        elif change == "another mask":
            batch(offered(own, "255.255.255.128", "192.0.2.1", 77), frame_of(CARD, WIRE, packet(far, own, 17, (123, port), b"late")))
        else:
            lab.ask(25, 0, 0, 0, [0] * 7)
            lab.run()
            outside(own)
            batch(frame_of(CARD, WIRE, packet(far, own, 17, (123, port), b"late")))
        lab.is_(change + ": the connection is over", net.heard(), {})
        outside("192.0.2.9")
        lab.run()


# ---- ratvisor as the router.

class Net:
    """Segments with a gateway, and what is right there by the design alone: who has which address, and where a packet goes."""

    def __init__(self, lab, segments, machines):
        """`segments` is {(switch, VLAN): (the gateway's address, mode)}, and `machines` is {vm: (switch, VLAN)}."""
        self.lab, self.segments, self.at = lab, segments, machines
        for n, switch in enumerate(sorted({s for s, _ in segments})):
            lab.is_("a switch", lab.ask(13, 0, switch, 50 + n), DONE)
        for (switch, vlan), (address, mode) in segments.items():
            lab.is_("a gateway", segment(lab, switch, vlan, address, mode), DONE)
        for vm, (switch, vlan) in machines.items():
            lab.machine(vm, room=64)
            lab.is_("a port", lab.ask(15, vm, ACCESS + 256, switch, [vlan]), DONE)
            lab.ports[vm].update(mode=ACCESS, switch=switch, vlans=[vlan])
            lab.ask(4, vm)

    def address(self, vm):
        return self.segments[self.at[vm]][0].rsplit(".", 1)[0] + f".{2 + vm}"

    def gateway(self, vm):
        return self.segments[self.at[vm]][0]

    def routes(self, a, b):
        """Whether a's packets for b's address are led on to b."""
        return self.at[a] != self.at[b] and self.at[a][0] == self.at[b][0] and all(self.segments[self.at[vm]][1] & ROUTE for vm in (a, b))

    def sends(self, vm, data, to=ROUTER):
        self.lab.send(vm, frame_of(to, mac(self.lab, vm), data))

    def heard(self):
        """What each machine got since, but for what ratvisor says by itself (IPv6)."""
        all_ = {vm: [f for f in self.lab.got(vm) if f[12:14] != b"\x86\xdd"] for vm in self.at}
        for vm in self.at:
            self.lab.room(vm, 64 - self.lab.ask(110, vm))
        return {vm: frames for vm, frames in all_.items() if frames}

    def led(self, to, data):
        """The frame that machine `to` is to get of the packet: one hop less, a header with the right checksum, and nothing else changed."""
        head = data[:8] + bytes([data[8] - 1]) + data[9:10] + b"\0\0" + data[12:20]
        n = sum(struct.unpack(">10H", head))
        while n >> 16:
            n = (n & 0xffff) + (n >> 16)
        return mac(self.lab, to) + ROUTER + b"\x08\0" + head[:10] + (0xffff - n).to_bytes(2, "big") + head[12:] + data[20:]


def routers(lab):
    return Net(lab, {(7, 10): ("10.40.10.1", ROUTE), (7, 20): ("10.40.20.1", BOTH), (7, 30): ("10.40.30.1", NAT), (7, 40): ("10.40.40.1", LOCAL),
                     (9, 10): ("192.168.10.1", BOTH), (9, 20): ("172.16.20.1", ROUTE)},
               {0: (7, 10), 1: (7, 20), 2: (7, 30), 3: (7, 40), 4: (9, 10), 5: (7, 10), 6: (9, 20), 63: (7, 20)})


def routed(lab, rng, rounds):
    """Between segments, without a card outside: exactly the pairs whose gateways both route, at the same switch; every byte of it."""
    net = routers(lab)
    done = 0
    for a in net.at:
        for b in net.at:
            if a == b:
                continue
            for protocol, ports, body in ((6, (4000, 22), b"abc"), (17, (4000, 53), b"name"), (17, (68, 69), body_of(1472)), (1, (8, 1), b"ping"), (1, (0, 1), b"pong")):
                data = packet(net.address(a), net.address(b), protocol, ports, body, ttl=rng.choice((2, 3, 64, 255)))
                net.sends(a, data)
                lab.is_("nothing goes outside", lab.run(), [])
                want = {b: [net.led(b, data)]} if net.routes(a, b) else {}
                lab.is_(f"{protocol} from {a} to {b}", net.heard(), want)
                done += len(want)
    lab.is_("so many went on", done, 5 * sum(net.routes(a, b) for a in net.at for b in net.at if a != b))
    lab.is_("and some pairs do", done > 20, True)
    # A frame's rest behind the packet goes on as it is.
    data = packet(net.address(0), net.address(1), 17, (1, 2), b"x")
    net.sends(0, data + bytes(17))
    lab.run()
    lab.is_("padding", net.heard(), {1: [net.led(1, data + bytes(17))]})


def resealed(data, at, value):
    """A packet of TCP with another byte in its header, and the checksum that is right then."""
    data = data[:at] + bytes([value]) + data[at + 1:]
    inner = data[20:36] + b"\0\0" + data[38:]
    n = sum(struct.unpack(f">{(len(inner) + 1) // 2}H", inner + b"\0" * (len(inner) % 2))) + sum(struct.unpack(">4H", data[12:20])) + 6 + len(inner)
    while n >> 16:
        n = (n & 0xffff) + (n >> 16)
    return data[:36] + (0xffff - n).to_bytes(2, "big") + data[38:]


def unrouted(lab, rng, rounds):
    """What a router must not lead on, though its address is right."""
    net = routers(lab)
    one, two, gate = net.address(0), net.address(1), net.gateway(0)
    good = packet(one, two, 6, (4000, 22), b"abc")

    def fixed(data):
        n = sum(struct.unpack(">10H", data[:10] + b"\0\0" + data[12:20]))
        while n >> 16:
            n = (n & 0xffff) + (n >> 16)
        return data[:10] + (0xffff - n).to_bytes(2, "big") + data[12:]

    asks, ping = packet(one, two, 17, (1, 2), b"xyz"), packet(one, two, 1, (8, 1), b"xyz")
    before = lab.ask(9, a=0)
    bad = {
        "the last hop": packet(one, two, 6, (4000, 22), ttl=1), "no hop": packet(one, two, 6, (4000, 22), ttl=0),
        "another machine's address": packet(net.address(5), two, 6, (4000, 22)), "no address": packet("0.0.0.0", two, 6, (4000, 22)),
        "the gateway's address": packet(gate, two, 6, (4000, 22)), "an address of the other segment": packet(net.address(63), two, 6, (4000, 22)),
        "a first piece": packet(one, two, 17, (1, 2), b"x" * 8, more=0x2000), "a last piece": packet(one, two, 17, (1, 2), b"x" * 8, more=1),
        "options": packet(one, two, 6, (4000, 22), options=b"\x01" * 4), "a wrong checksum": good[:10] + bytes([good[10] ^ 1]) + good[11:],
        "a header of 16 bytes": fixed(b"\x44" + good[1:]), "IPv6 by its version": fixed(b"\x65" + good[1:]),
        "longer than the frame": fixed(good[:2] + (len(good) + 1).to_bytes(2, "big") + good[4:]),
        "shorter than a header": fixed(good[:2] + (19).to_bytes(2, "big") + good[4:]),
        "TCP's header is cut": fixed(good[:2] + (39).to_bytes(2, "big") + good[4:]),
        "UDP is longer than its packet": fixed(packet(one, two, 17, (1, 2), b"xy")[:24] + b"\0\x0b" + packet(one, two, 17, (1, 2), b"xy")[26:]),
        "UDP is shorter than its header": fixed(packet(one, two, 17, (1, 2), b"xy")[:24] + b"\0\x07" + packet(one, two, 17, (1, 2), b"xy")[26:]),
        "TCP's header says that it has 16 bytes": resealed(good, 32, 0x40), "TCP's header goes on behind the packet": resealed(good, 32, 0x60),
        "TCP's checksum": good[:36] + bytes([good[36] ^ 1]) + good[37:], "a byte of what TCP carries": good[:-1] + bytes([good[-1] ^ 1]),
        "UDP's checksum": asks[:26] + bytes([asks[26] ^ 1]) + asks[27:], "a byte of what UDP carries": asks[:-1] + bytes([asks[-1] ^ 1]),
        "a ping's checksum": ping[:22] + bytes([ping[22] ^ 1]) + ping[23:], "a byte of what a ping carries": ping[:-1] + bytes([ping[-1] ^ 1]),
        "another protocol": packet(one, two, 47, (0, 0)), "an ICMP message that is none of the two": packet(one, two, 1, (5, 1)),
        "its own segment": packet(one, net.address(5), 6, (4000, 22)), "itself": packet(one, one, 6, (4000, 22)),
        "a machine's number in a network that it is not in": packet(one, "10.40.40.3", 6, (4000, 22)), "in a private one": packet(one, "10.213.1.3", 6, (4000, 22)),
        "nobody's address": packet(one, "10.40.20.9", 6, (4000, 22)), "the segment's last": packet(one, "10.40.20.255", 17, (1, 2)),
        "its first": packet(one, "10.40.20.0", 17, (1, 2)), "the other gateway": packet(one, "10.40.20.1", 6, (4000, 22)),
        "the other gateway, a ping": packet(one, "10.40.20.1", 1, (8, 1)), "a private network": packet(one, "10.213.1.2", 6, (4000, 22)),
        "ratvisor itself": packet(one, gate, 6, (4000, 22)), "its name server, which leads nowhere": packet(one, gate, 17, (4000, 53), b"x"),
        "outside": packet(one, "198.51.100.7", 6, (4000, 443)), "all": packet(one, "255.255.255.255", 17, (1, 2)), "a group": packet(one, "224.0.0.251", 17, (1, 2)),
        "the machine itself, by loopback": packet(one, "127.0.0.1", 17, (1, 2)),
    }
    for what, data in bad.items():
        net.sends(0, data)
        lab.is_(what + ": nothing outside", lab.run(), [])
        lab.is_(what, net.heard(), {})
    lab.is_("each is counted", lab.ask(9, a=0), before + len(bad))
    net.sends(0, good)
    lab.run()
    lab.is_("the good one", net.heard(), {1: [net.led(1, good)]})
    for what, data in (("a TCP header of 24 bytes", resealed(packet(one, two, 6, (4000, 22), b"\1\1\1\1abc"), 32, 0x60)), ("UDP without a checksum", asks[:26] + b"\0\0" + asks[28:])):
        net.sends(0, data)
        lab.run()
        lab.is_(what, net.heard(), {1: [net.led(1, data)]})
    net.sends(0, good, to=mac(lab, 1))
    lab.run()
    lab.is_("not to the router's card", net.heard(), {})

    # Who is not there, and who has just come.
    lab.ask(6, 1)
    net.sends(0, good)
    lab.run()
    lab.is_("to a stopped one", net.heard(), {})
    lab.ask(4, 1, 1)
    net.sends(0, good)
    lab.run()
    lab.is_("to a new clone", net.heard(), {})
    back = packet(two, one, 6, (22, 4000))
    net.sends(1, back)
    lab.run()
    lab.is_("from it", net.heard(), {})
    lab.send(1, dhcp(mac(lab, 1)))
    lab.run()
    net.heard()
    lab.is_("settled", lab.ask(5, 1), 1)
    net.sends(1, back)
    lab.run()
    lab.is_("then", net.heard(), {0: [net.led(0, back)]})
    # A gateway that is taken away leads nowhere.
    lab.is_("taken away", lab.ask(17, 0, 20, 7), DONE)
    net.sends(0, good)
    lab.run()
    lab.is_("no gateway there", net.heard(), {})


def options_of(frame):
    at, found = 282, {}
    while at < len(frame) and frame[at] != 255:
        if frame[at] == 0:
            at += 1
            continue
        found[frame[at]] = frame[at + 2:at + 2 + frame[at + 1]]
        at += 2 + frame[at + 1]
    return found


def given(lab, rng, rounds):
    """What ratvisor gives a machine of a segment: its address, a mask, the most bytes; a router and names only where there are such."""
    net = routers(lab)
    for outside in (False, True):
        if outside:
            with_outside(lab)
        for vm in net.at:
            gate, mode = net.segments[net.at[vm]]
            peers = [other for other in net.at if other != vm and net.at[other] == net.at[vm]]
            ask = dhcp(mac(lab, vm))
            lab.send(vm, ask)
            lab.run()
            heard = net.heard()
            offer = heard.pop(vm)
            lab.is_("the segment hears the question", heard, {other: [ask] for other in peers})
            lab.is_("one offer", len(offer), 1)
            offer = offer[0]
            lab.is_("from the gateway", (offer[:12], offer[26:30]), (mac(lab, vm) + ROUTER, ip(gate).to_bytes(4, "big")))
            lab.is_("the address", offer[58:62], ip(net.address(vm)).to_bytes(4, "big"))
            own = ip(gate).to_bytes(4, "big")
            want = {53: b"\x02", 54: own, 51: (86400).to_bytes(4, "big"), 1: b"\xff\xff\xff\0", 26: (1480).to_bytes(2, "big")}
            if mode != LOCAL:
                want[3] = own
            if outside and mode & NAT:
                want[6] = own
            lab.is_(f"machine {vm} is told", options_of(offer), want)
            lab.send(vm, arp(mac(lab, vm), ip(net.address(vm)).to_bytes(4, "big"), own))
            lab.run()
            answer = net.heard().pop(vm)
            lab.is_("the gateway's card", [(f[:12], f[20:32]) for f in answer], [(mac(lab, vm) + ROUTER, b"\0\x02" + ROUTER + own)])
            net.sends(vm, packet(net.address(vm), gate, 1, (8, 9), b"there?"))
            lab.run()
            answer = net.heard()
            lab.is_("a ping", {k: [(f[:12], f[26:35], f[42:48]) for f in v] for k, v in answer.items()},
                    {vm: [(mac(lab, vm) + ROUTER, own + ip(net.address(vm)).to_bytes(4, "big") + b"\0", b"there?")]})
    lab.send(0, dhcp(mac(lab, 5))[:6] + mac(lab, 0) + dhcp(mac(lab, 5))[12:])
    lab.run()
    lab.is_("not for another's card", [k for k in net.heard() if k == 0], [])


def natted_direct(lab, rng, rounds):
    """The same through ratvisor's own driver, which nothing holds up."""
    lab.direct()
    natted(lab, rng, rounds)


def natted(lab, rng, rounds):
    """From a segment to the outside and back: only where the gateway leads there, and only to who asked."""
    net = routers(lab)
    with_outside(lab)
    far = "198.51.100.7"
    for vm in net.at:
        leads = net.segments[net.at[vm]][1] & NAT
        for protocol, ports in ((6, (4000, 443)), (17, (4001, 123)), (1, (8, 5))):
            data = packet(net.address(vm), far, protocol, ports, b"question")
            net.sends(vm, data)
            out = ipv4(lab.run())
            lab.is_(f"{protocol} of machine {vm} goes outside", len(out), int(bool(leads)))
            lab.is_("and to nobody here", net.heard(), {})
            if not leads:
                continue
            f = out[0]
            lab.is_("from ratvisor's address", (f[:12], f[26:34]), (WIRE + CARD, ip("192.0.2.9").to_bytes(4, "big") + ip(far).to_bytes(4, "big")))
            lab.is_("what it says", inside(f)[-8:], b"question")
            if protocol == 1:
                reply = packet(far, "192.0.2.9", 1, (0, int.from_bytes(f[40:42], "big")), b"answer")
                reply = icmp_as(reply, f[38:42])
            else:
                reply = packet(far, "192.0.2.9", protocol, (ports[1], int.from_bytes(f[34:36], "big")), b"answer")
            lab.turn(frame_of(CARD, WIRE, reply))
            heard = net.heard()
            lab.is_("the answer is for it alone", [(k, len(v)) for k, v in heard.items()], [(vm, 1)])
            got = heard[vm][0]
            lab.is_("and says so", (got[:12], got[26:34], inside(got)[-6:]),
                    (mac(lab, vm) + ROUTER, ip(far).to_bytes(4, "big") + ip(net.address(vm)).to_bytes(4, "big"), b"answer"))
            if protocol != 1:
                lab.is_("at its port", got[36:38], ports[0].to_bytes(2, "big"))
            lab.turn(frame_of(CARD, WIRE, packet("198.51.100.8", *reply_ports(reply), b"other") if protocol != 1 else icmp_as(packet("198.51.100.8", "192.0.2.9", 1, (0, 1)), b"\xff\xfe\0\1")))
            lab.is_("not from another", net.heard(), {})
    # Names go to the server outside, whoever is asked for them.
    net.sends(1, packet(net.address(1), net.gateway(1), 17, (4002, 53), b"name?"))
    out = ipv4(lab.run())
    lab.is_("names", [(f[30:34], f[36:38]) for f in out], [(ip("192.0.2.1").to_bytes(4, "big"), b"\0\x35")])
    reply = packet("192.0.2.1", "192.0.2.9", 17, (53, int.from_bytes(out[0][34:36], "big")), b"it is")
    lab.turn(frame_of(CARD, WIRE, reply))
    heard = net.heard()
    lab.is_("come from the gateway", [(k, [f[26:30] for f in v]) for k, v in heard.items()], [(1, [ip(net.gateway(1)).to_bytes(4, "big")])])
    # What is local is never sent outside, whoever has it.
    for to in ("10.40.10.77", "10.40.40.5", "192.168.10.6", "10.213.7.2", "10.213.0.1", "10.40.20.1"):
        net.sends(2, packet(net.address(2), to, 6, (4000, 22)))
        lab.is_(f"{to} is not outside", ipv4(lab.run()), [])
        lab.is_("nor does it get there", net.heard(), {})
    # The answer comes when the machine is gone, and when another has its place.
    net.sends(2, packet(net.address(2), far, 17, (4005, 123), b"question"))
    out = ipv4(lab.run())
    late = frame_of(CARD, WIRE, packet(far, "192.0.2.9", 17, (123, int.from_bytes(out[0][34:36], "big")), b"late"))
    lab.ask(6, 2)
    lab.turn(late)
    lab.is_("to a stopped one", net.heard(), {})
    lab.ask(7, 2, 0, 5)
    lab.ask(4, 2)
    lab.turn(late)
    lab.is_("to the next in its place", net.heard(), {})
    # Another address outside: the connections are over.
    net.sends(1, packet(net.address(1), far, 17, (4005, 123), b"question"))
    out = ipv4(lab.run())
    lab.ask(25, 0, 0, 0, [ip("192.0.2.19"), ip("255.255.255.0"), ip("192.0.2.1"), int.from_bytes(WIRE, "big"), ip("192.0.2.1")])
    lab.run()
    for own in ("192.0.2.9", "192.0.2.19"):
        lab.turn(frame_of(CARD, WIRE, packet(far, own, 17, (123, int.from_bytes(out[0][34:36], "big")), b"late")))
        lab.is_("over", net.heard(), {})
    # A forward into the segment.
    lab.is_("a forward", lab.ask(20, 2, 2200, 22), DONE)
    lab.is_("not to one that has no way outside", [lab.ask(20, vm, 2201, 22) for vm in (0, 3)], [NO_NAT, NO_NAT])
    lab.turn(frame_of(CARD, WIRE, packet(far, "192.0.2.19", 6, (5555, 2200), b"hello")))
    heard = net.heard()
    lab.is_("in", [(k, [(f[26:34], f[36:38]) for f in v]) for k, v in heard.items()],
            [(2, [(ip(far).to_bytes(4, "big") + ip(net.address(2)).to_bytes(4, "big"), b"\0\x16")])])
    for liar in (net.address(1), net.address(3), net.gateway(2), "10.213.5.2"):     # nobody outside is in a network of ours
        lab.turn(frame_of(CARD, WIRE, packet(liar, "192.0.2.19", 6, (5556, 2200), b"hello")))
        lab.is_(f"not from outside as {liar}", net.heard(), {})
    # The network outside becomes one of those here: that segment has no way there, and the others still do.
    lab.ask(25, 0, 0, 0, [ip("10.40.30.200"), ip("255.255.255.0"), ip("10.40.30.254"), int.from_bytes(WIRE, "big"), ip("10.40.30.254")])
    lab.run()
    for vm, ways in ((2, 0), (1, 1)):
        net.sends(vm, packet(net.address(vm), far, 17, (4006, 123), b"question"))
        lab.is_(f"the network outside is machine 2's: machine {vm}", len(ipv4(lab.run())), ways)


def inside(frame):
    """The packet of a frame, without what is behind it."""
    return frame[14:14 + int.from_bytes(frame[16:18], "big")]


def reply_ports(reply):
    return "192.0.2.9", reply[9], struct.unpack(">HH", reply[20:24])


def icmp_as(data, who):
    """The ICMP packet with the identifier and the number `who`."""
    inner = data[20:22] + b"\0\0" + who + data[28:]
    padded = inner + b"\0" * (len(inner) % 2)
    n = sum(struct.unpack(f">{len(padded) // 2}H", padded))
    while n >> 16:
        n = (n & 0xffff) + (n >> 16)
    return data[:20] + inner[:2] + (0xffff - n).to_bytes(2, "big") + inner[4:]


def drive(lab, rng, rounds):
    """The words on the drive, as docs/INVENTORY.md has them. The first is the machine in slot 2 of its example `bank-2`."""
    row = lambda kind, n=0, *more: [lab.ask(39, n, kind, i, more) for i in range(64 if kind < 4 else 8)]
    number = lambda *b: int.from_bytes(bytes(b), "little")
    lab.is_("a switch", lab.ask(13, 0, 3, 0x62616c), DONE)
    lab.is_("a port", lab.ask(15, 2, ACCESS + 256, 3, [10]), DONE)
    lab.ask(3, 2, int.from_bytes(bytes.fromhex("525600000003"), "big"))
    at = lab.ask(26, 2)
    lab.is_("the port", row(0, 2, 2), [7] * 12 + [ACCESS, 3, 1, 10] + [0] * 7 + [number(0x52, 0x56, 0, 0, 0, 3), 2, at] + [7] * 38)
    lab.is_("a trunk", lab.ask(15, 5, TRUNK + 256 * 8, 3, list(range(4087, 4095))), DONE)
    lab.is_("its port", row(0, 5, 5), [7] * 12 + [TRUNK, 3, 8] + list(range(4087, 4095)) + [number(2, 0x72, 0x61, 0x74, 0x76, 0x35), 5, lab.ask(26, 5)] + [7] * 38)
    lab.is_("the switch", row(1), [3, 0x62616c] + [0] * 62)
    lab.is_("no switch", row(1, 1), [0] * 64)
    lab.is_("a gateway", segment(lab, 3, 10, "10.40.10.1", BOTH), DONE)
    got = row(2)
    lab.is_("the gateway", (got[:5], got[6:]), ([3, 10, ip("10.40.10.1"), 24, BOTH], [0] * 58))
    lab.is_("with the policy of then", got[5] > 0, True)
    lab.is_("no gateway", row(2, 1), [0] * 64)
    lab.is_("no uplink, but the policy", row(3), [0] * 13 + [got[5]] + [0] * 50)
    lab.is_("the gateway goes", lab.ask(17, 0, 10, 3), DONE)
    lab.is_("an uplink", lab.ask(18, 0, TRUNK + 512, 3, [10, 20]), DONE)
    made = row(3)
    lab.is_("the uplink", (made[:13], made[14:]), ([2, 3, 2, 10, 20] + [0] * 6 + [number(2, 0x52, 0x56, 0, 0, 0xff), PROFILE], [0] * 50))
    lab.is_("with a later policy", made[13] > got[5] + 1, True)
    lab.is_("read again they are the same", [lab.ask(39, vm, kind, 64) for vm, kind in ((2, 0), (5, 0), (0, 3))], [1, 1, 1])
    lab.is_("a forward", row(4, 0, 2200, 9, 5, 22), [2200, 9, 5, 22, 0, 0, 0, 0])


def cards(lab, rng, rounds):
    """What a machine's driver sees of its network card: that there is one, whether ratvisor has a real one or not; its own address; and its cable."""
    for there in (False, True):
        if there:
            with_outside(lab)
        for vm in (0, 5, 63):
            seen = lambda: bytes(lab.ask(38, vm, i) for i in range(8))
            place = bytes((2, 0x72, 0x61, 0x74, 0x76, 0x30 + vm))
            lab.is_("there is one", lab.ask(38, vm, 8), 1)
            lab.is_("the card of its place, and the cable is in", seen(), place + b"\1\0")
            lab.ask(7, vm, 6, int.from_bytes(b"\2RV\1\7" + bytes((vm,)), "little"))
            lab.is_("the card that was given to it", seen(), b"\2RV\1\7" + bytes((vm,)) + b"\1\0")
            for link, up in ((2, 0), (1, 1), (0, 1)):
                lab.ask(7, vm, 1, link)
                lab.is_(f"its cable, for {link}", seen()[6:], bytes((up, 0)))
            lab.ask(7, vm, 6, 0)
            lab.is_("the card of its place again", seen()[:6], place)


def cables(lab, rng, rounds):
    """A running machine hears once that its cable was taken out, or put in; one with the interrupt masked hears it later."""
    for vm in (0, 1, 63):
        lab.machine(vm)
        lab.ask(108, vm, 0, 0x41 + vm)
    told = lambda: [vm for vm in (0, 1, 63) if lab.ask(109, vm, 0, 0x41 + vm)]
    lab.run()
    lab.is_("nothing changed", told(), [])
    lab.ask(7, 1, 1, 2)
    lab.run()
    lab.is_("out", told(), [1])
    lab.run()
    lab.is_("once", told(), [])
    lab.ask(7, 63, 1, 1)
    lab.run()
    lab.is_("in, as it was", told(), [])
    lab.ask(108, 63, 1, 0x41 + 63)
    lab.ask(7, 63, 1, 2)
    lab.ask(7, 1, 1, 1)
    lab.run()
    lab.is_("in again, and the other is masked", told(), [1])
    lab.ask(108, 63, 0, 0x41 + 63)
    lab.run()
    lab.is_("later", told(), [63])
    lab.ask(106, 0, int.from_bytes(CARD, "little"))
    lab.run()
    lab.ask(106, 0, 0)
    lab.run()
    lab.is_("a real card that comes or goes is no cable", told(), [])


# ---- The uplink.

STAGES = WAY_SHUT, WAY_READY, WAY_WAITS, WAY_OPEN, WAY_DOUBT = range(5)
ELSE = bytes.fromhex("0600000000aa")                             # who is out there
ELSE_2 = bytes.fromhex("0600000000ab")


class Uplink:
    """Four machines, and the wire as one more port. What is right is worked out from the frame and the ports, as in `expected`."""

    def __init__(self, lab, mode, vlans, opened=True):
        self.lab, self.vlans, self.mode = lab, vlans, mode
        lab.direct()
        for n, switch in enumerate((7, 9)):
            lab.is_("a switch", lab.ask(13, 0, switch, 60 + n), DONE)
        lab.machine(0, ACCESS, 7, [10], room=64)
        lab.machine(1, ACCESS, 7, [20], room=64)
        lab.machine(2, TRUNK, 7, [10, 20, 30], room=64)
        lab.machine(3, ACCESS, 9, [10], room=64)
        lab.machine(4, ACCESS, 7, [10], room=64)
        lab.is_("the uplink", lab.ask(18, 0, mode + 256 * len(vlans), 7, vlans), DONE)
        if opened:
            self.open()

    def open(self):
        self.lab.is_("the card is looked at", self.lab.ask(30), DONE)
        self.lab.is_("opened", self.lab.ask(31), DONE)
        self.lab.run()
        self.lab.is_("and open", self.stage(), WAY_OPEN)

    def stage(self):
        return self.lab.ask(34)

    def here(self, mac):
        return mac in [p["mac"] for p in self.lab.ports.values()] + [ROUTER, CARD]

    def out(self, vm, frame):
        """What the wire is to get of a machine's frame."""
        port = self.lab.ports[vm]
        came = take_in(port, frame)
        if came is None or port["switch"] != 7 or came[0] not in self.vlans or not came[1][0] & 1 and self.here(came[1][:6]):
            return []
        vlan, plain = came
        return [plain if self.mode == ACCESS else plain[:12] + b"\x81\0" + vlan.to_bytes(2, "big") + plain[12:]]

    def in_(self, frame):
        """What each machine is to get of a frame from the wire."""
        source = frame[6:12]
        if source[0:1] and (source[0] & 1 or source == bytes(6)) or self.here(source):
            return {}
        ports = dict(self.lab.ports)
        ports["wire"] = {"mode": self.mode, "switch": 7, "vlans": self.vlans, "mac": source}
        return expected(ports, "wire", frame)

    def got(self):
        frames = {vm: self.lab.got(vm) for vm in self.lab.ports}
        for vm, f in frames.items():
            self.lab.room(vm, len(f))
        return {vm: f for vm, f in frames.items() if f}

    def leaves(self, what, vm, frame, want=None, inside=None):
        want = self.out(vm, frame) if want is None else want
        self.lab.send(vm, frame)
        self.lab.is_(f"{what}: on the wire", self.lab.run(), want)
        self.lab.is_(f"{what}: here", self.got(), {k: [v] for k, v in expected(self.lab.ports, vm, frame).items()})
        return bool(want)

    def comes(self, what, frame, want=None):
        want = self.in_(frame) if want is None else want
        self.lab.turn(frame)
        self.lab.is_(f"{what}: nothing goes back", self.lab.run(), [])
        self.lab.is_(f"{what}: here", self.got(), {k: [v] for k, v in want.items()})
        return bool(want)


def uplink_access(lab, rng, rounds):
    """The wire at an access port of VLAN 10: no tags there, and nobody of another VLAN."""
    up = Uplink(lab, ACCESS, [10])
    for size in (0, 46, 1500):
        body = body_of(size)
        lab.is_("one for outside", up.leaves("to a card outside", 0, frame_of(ELSE, mac(lab, 0), body)), True)
        up.leaves("to all", 0, frame_of(MANY, mac(lab, 0), body))
        up.leaves("from the trunk", 2, frame_of(ELSE, mac(lab, 2), body, tag=10))
        lab.is_("for one here", list(up.in_(frame_of(mac(lab, 0), ELSE, body))), [0])
        up.comes("for one here", frame_of(mac(lab, 0), ELSE, body))
        up.comes("for the trunk", frame_of(mac(lab, 2), ELSE, body))
        lab.is_("for all", sorted(up.in_(frame_of(MANY, ELSE, body))), [0, 2, 4])
        up.comes("for all", frame_of(MANY, ELSE, body))
    refused = lab.ask(35)
    for what, frame in {
        "a tag": frame_of(MANY, ELSE, body_of(60), tag=10), "a provider's": frame_of(MANY, ELSE, body_of(60), tag=10, tag_type=0x88A8),
        "for bridges": frame_of(bytes.fromhex("0180c2000000"), ELSE, body_of(60)), "a machine's own card": frame_of(MANY, mac(lab, 0), body_of(60)),
        "a card at another switch": frame_of(mac(lab, 0), mac(lab, 3), body_of(60)), "ratvisor's in the segments": frame_of(MANY, ROUTER, body_of(60)),
        "the station's own": frame_of(MANY, CARD, body_of(60)), "a sender that is many": frame_of(mac(lab, 0), MANY, body_of(60)),
        "no sender": frame_of(mac(lab, 0), bytes(6), body_of(60)),
    }.items():
        up.comes(what, frame, {})
    lab.is_("each is counted", lab.ask(35), refused + 9)
    for what, frame in {"nobody here": frame_of(ELSE_2, ELSE, body_of(60)), "VLAN 20's": frame_of(mac(lab, 1), ELSE, body_of(60)),
                        "another switch's": frame_of(mac(lab, 3), ELSE, body_of(60)), "ratvisor": frame_of(ROUTER, ELSE, arp(ELSE, bytes(4), bytes(4))[14:], 0x806),
                        "the station": frame_of(CARD, ELSE, body_of(60))}.items():
        up.comes("for " + what, frame, {})
    for what, vm, frame in (("another VLAN", 1, frame_of(ELSE, mac(lab, 1), body_of(60))), ("another VLAN, to all", 1, frame_of(MANY, mac(lab, 1), body_of(60))),
                            ("the trunk's other VLAN", 2, frame_of(ELSE, mac(lab, 2), body_of(60), tag=20)), ("another switch", 3, frame_of(MANY, mac(lab, 3), body_of(60))),
                            ("one here", 0, frame_of(mac(lab, 4), mac(lab, 0), body_of(60))), ("one here of another VLAN", 0, frame_of(mac(lab, 1), mac(lab, 0), body_of(60))),
                            ("one at another switch", 0, frame_of(mac(lab, 3), mac(lab, 0), body_of(60))), ("ratvisor", 0, frame_of(ROUTER, mac(lab, 0), body_of(60))),
                            ("the station", 0, frame_of(CARD, mac(lab, 0), body_of(60))), ("another's card", 0, frame_of(ELSE, mac(lab, 4), body_of(60))),
                            ("for bridges", 0, frame_of(bytes.fromhex("0180c200000e"), mac(lab, 0), body_of(60)))):
        up.leaves(what, vm, frame, [])


def uplink_trunk(lab, rng, rounds):
    """The wire at a trunk with 10 and 20: always one tag, with nothing in it but the VLAN."""
    up = Uplink(lab, TRUNK, [10, 20])
    full = body_of(1500)
    lab.is_("1518 bytes", [len(f) for f in up.out(0, frame_of(ELSE, mac(lab, 0), full))], [1518])
    up.leaves("the longest", 0, frame_of(ELSE, mac(lab, 0), full))
    up.leaves("from the trunk", 2, frame_of(ELSE, mac(lab, 2), full, tag=20))
    up.leaves("priorities stay here", 2, frame_of(ELSE, mac(lab, 2), full, tag=0xF00A))
    lab.is_("30 is not there", up.leaves("30", 2, frame_of(ELSE, mac(lab, 2), full, tag=30)), False)
    lab.is_("back", sorted(up.in_(frame_of(MANY, ELSE, full, tag=20))), [1, 2])
    for tag in (10, 20, 0xE00A, 0x1014):
        up.comes(f"tag {tag:#x}", frame_of(MANY, ELSE, full, tag=tag))
        up.comes(f"tag {tag:#x}, for one", frame_of(mac(lab, 1), ELSE, full, tag=tag))
    refused = lab.ask(35)
    for what, frame in {"no tag": frame_of(MANY, ELSE, body_of(60)), "30": frame_of(MANY, ELSE, body_of(60), tag=30), "0": frame_of(MANY, ELSE, body_of(60), tag=0),
                        "4095": frame_of(MANY, ELSE, body_of(60), tag=4095), "a provider's": frame_of(MANY, ELSE, body_of(60), tag=10, tag_type=0x88A8),
                        "two": frame_of(MANY, ELSE, b"\0\x14" + body_of(60), tag=10, kind=0x8100)}.items():
        up.comes(what, frame, {})
    lab.is_("each is counted", lab.ask(35), refused + 6)


def uplink_anything(lab, rng, rounds):
    """Any frames, both ways at once."""
    up = Uplink(lab, TRUNK, [10, 20])
    passed = 0
    for n in range(rounds):
        size, kind = rng.choice((0, 2, 46, rng.randrange(1500), 1499, 1500, 1501)), rng.choice((0x800, 0x806, 0x86DD, 46, 0x8100 if rng.random() < 0.1 else 0x800))
        to = rng.choice((MANY, ELSE, ELSE_2, ROUTER, CARD, bytes.fromhex("01005e0000fb"), *[p["mac"] for p in lab.ports.values()]))
        body = bytes(rng.randrange(256) for _ in range(size))
        if rng.random() < 0.5:
            tag = rng.choice((10, 20, 30, 0)) + (rng.randrange(16) << 12) if rng.random() < 0.95 else None
            frame = frame_of(to, rng.choice((ELSE, ELSE, ELSE_2, mac(lab, rng.randrange(5)))), body, kind, tag)
            if len(frame) <= (1518 if tag is not None else 1514):    # rv_nic drops the others: tools/net-uplink.py
                passed += up.comes(f"frame {n}", frame)
        else:
            vm = rng.randrange(5)
            tag = rng.choice((10, 20, 30)) if vm == 2 else None
            passed += up.leaves(f"frame {n}", vm, frame_of(to, mac(lab, vm), body, kind, tag))
    lab.is_("some of them go on", passed > rounds // 10, True)


def uplink_doubts(lab, rng, rounds):
    """The way is open only while everything that it was opened for holds; and if not, only here is anything done."""
    up = Uplink(lab, ACCESS, [10], opened=False)
    hello, inside = frame_of(ELSE, mac(lab, 0), body_of(60)), frame_of(mac(lab, 4), mac(lab, 0), body_of(60))

    def shut(what, stage):
        lab.is_(f"{what}: the stage", up.stage(), stage)
        up.leaves(what, 0, hello, [])
        up.leaves(what + ", to all", 0, frame_of(MANY, mac(lab, 0), body_of(60)), [])
        up.leaves(what + ", here", 0, inside, [])
        if lab.ask(112, data=frame_of(mac(lab, 0), ELSE, body_of(60))):
            lab.is_(what + ": nothing comes", (lab.run(), up.got()), ([], {}))

    shut("not looked at", WAY_SHUT)
    lab.is_("not opened before that", lab.ask(31), UNAVAILABLE)
    lab.is_("looked at", lab.ask(30), DONE)
    shut("only looked at", WAY_READY)
    lab.ask(37)
    lab.is_("the card stopped since", lab.ask(31), UNAVAILABLE)
    shut("stopped since", WAY_READY)
    lab.is_("looked at", lab.ask(30), DONE)
    lab.ask(36, 0, 1, 0)
    lab.is_("another policy than the one that was looked at", lab.ask(31), UNAVAILABLE)
    up.open()
    up.leaves("open", 0, hello, [hello])

    lab.ask(114, 0, 0, 0)
    lab.run()
    shut("the link is lost", WAY_DOUBT)
    lab.is_("the card stopped", (lab.ask(34, a=2), lab.ask(34, a=4)), (0, 1))
    lab.ask(114, 0, 1, 0)
    shut("the link is back, and nobody looked again", WAY_DOUBT)
    lab.is_("nor is it opened", lab.ask(31), UNAVAILABLE)
    lab.ask(114, 0, 0, 0)
    lab.is_("looked at without a link", (lab.ask(30), lab.ask(31)), (DONE, DONE))
    shut("it waits for the link", WAY_WAITS)
    lab.ask(114, 0, 1, 0)
    lab.run()
    lab.is_("open by itself", up.stage(), WAY_OPEN)
    up.got()
    up.leaves("open again", 0, hello, [hello])

    lab.ask(36, 0, 1, 0)
    lab.run()
    shut("the graph has another uplink", WAY_DOUBT)
    up.open()
    # The same station, but the uplink was made for another card.
    lab.ask(36, 0, 0, 0, [PROFILE ^ 0x15F38086])
    lab.run()
    shut("made for another card", WAY_DOUBT)
    lab.is_("not for this card", (lab.ask(30), lab.ask(34, a=1), lab.ask(31)), (UNAVAILABLE, UNAVAILABLE, UNAVAILABLE))
    lab.ask(36, 0, 0, 0, [PROFILE ^ 0x15F38086])
    up.open()
    lab.ask(106, 0, int.from_bytes(ELSE_2, "little"))
    lab.run()
    shut("another station", WAY_DOUBT)
    lab.is_("not for this card", lab.ask(30), UNAVAILABLE)
    lab.ask(106, 0, int.from_bytes(CARD, "little"))
    up.open()
    for profile in (0x15F38086, 0x125C8086, 0x10C88086, 0):
        lab.ask(111, 0, 1, profile)
        lab.run()
        shut(f"profile {profile:#x}", WAY_DOUBT)
        lab.is_("not with this card", (lab.ask(30), lab.ask(34, a=1)), (NEEDS_DIRECT, NEEDS_DIRECT))
        lab.ask(111, 0, 1, 0x10C98086)
        up.open()
    lab.ask(111, 0, 0, 0x10C98086)
    lab.run()
    shut("the firmware has the card", WAY_DOUBT)
    lab.is_("not with that", lab.ask(30), NEEDS_DIRECT)
    lab.ask(111, 0, 1, 0x10C98086)
    up.open()

    # The card itself is reset, or set in another way, and nobody told ratvisor: its own word for the card is as before.
    for what, register, value in (("its ring for what comes is off", 0xc028, 0), ("its ring for what goes is off", 0xe028, 0), ("it takes nothing", 0x100, 0),
                                  ("it takes only what is for its own address", 0x100, 0x04008012), ("it takes tags out of frames", 0, 0x40000040), ("it sends nothing", 0x400, 0)):
        lab.ask(115, 0, register, value)
        lab.run()
        shut(what, WAY_DOUBT)
        up.open()
        up.leaves("open again", 0, hello, [hello])
    lab.is_("looked at", lab.ask(30), DONE)
    lab.ask(115, 0, 0xc028, 0)
    lab.is_("nor is it opened if that was before", lab.ask(31), UNAVAILABLE)
    up.open()

    # A card that sends no more holds up nobody.
    lab.ask(114, 0, 1, 1)
    full = lab.ask(35, a=1)
    for n in range(80):
        lab.send(0, hello)
        lab.run()
    lab.is_("64 are with the card, and the others are counted", lab.ask(35, a=1), full + 16)
    up.leaves("one here", 0, inside, [])
    lab.is_("doubt", lab.ask(32), 1)
    lab.ask(114, 0, 1, 0)
    up.open()
    lab.is_("nothing of before is sent now", lab.run(), [])

    # Back to NAT: only once the graph has no uplink.
    lab.is_("not while there is one", lab.ask(33), REFUSED)
    lab.is_("no uplink", lab.ask(19), DONE)
    lab.run()
    shut("the graph has none", WAY_DOUBT)
    lab.is_("closed", lab.ask(33), DONE)
    lab.is_("NAT's again", (up.stage(), lab.ask(34, a=2), lab.ask(34, a=3)), (WAY_SHUT, 1, 0))
    lab.machine(5)
    with_outside(lab)
    lab.send(5, frame_of(ROUTER, mac(lab, 5), packet("10.213.5.2", "198.51.100.7", 17, (4000, 123), b"question")))
    lab.is_("a private machine is outside", [f[26:30] for f in ipv4(lab.run())], [ip("192.0.2.9").to_bytes(4, "big")])
    up.leaves("and the switch is not", 0, hello, [])


def uplink_beside(lab, rng, rounds):
    """Beside an uplink nothing is NAT's: a private machine has ratvisor, and no way outside."""
    up = Uplink(lab, ACCESS, [10])
    lab.machine(5)
    lab.send(5, arp(mac(lab, 5), bytes([10, 213, 5, 2]), bytes([10, 213, 5, 1])))
    lab.send(5, frame_of(ROUTER, mac(lab, 5), packet("10.213.5.2", "198.51.100.7", 17, (4000, 123), b"question")))
    lab.send(5, frame_of(ELSE, mac(lab, 5), body_of(60)))
    lab.is_("nothing on the wire", lab.run(), [])
    lab.is_("an answer", [f[12:14].hex() for f in lab.got(5) if f[12:14] != b"\x86\xdd"], ["0806"])
    lab.is_("nobody else hears it", [lab.got(vm) for vm in range(5)], [[]] * 5)
    lab.ask(6, 0)
    lab.turn(frame_of(mac(lab, 0), ELSE, body_of(60)))
    lab.run()
    lab.is_("nothing to a stopped one", lab.got(0), [])
    lab.ask(7, 4, 0, 9)
    lab.turn(frame_of(MANY, ELSE, body_of(60)))
    lab.run()
    lab.is_("nor to one that has the place of another", (lab.got(4), len(lab.got(2))), ([], 1))
    lab.send(4, frame_of(ELSE, mac(lab, 4), body_of(60)))
    lab.is_("nor from it", lab.run(), [])


SCENARIOS = [edits, typed, told, drive, routed, unrouted, given, natted, natted_direct, cards, cables, uplink_access, uplink_trunk, uplink_anything, uplink_doubts, uplink_beside, forwards, two_ways, two_ways_six, waiting_tcp, waiting_udp, waiting_tcp_six, waiting_udp_six, many_ways, full, pressed, leases, unicast, lengths, tags, same_vlan, sources, flood, busy, shut, clone, held_place, private, beside, outside, refused, anything]


# ---------------------------------------------------------------------------------------------------------------------------
# The same as it is typed, with Linux in the machines.
# ---------------------------------------------------------------------------------------------------------------------------

def load_uplink():
    spec = importlib.util.spec_from_file_location("net_uplink", Path(__file__).resolve().parent / "net-uplink.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


UPLINK = load_uplink()


# In a machine: writes down what comes to its port 5000.
HEAR = "(perl -MSocket -e 'socket(S,2,2,0);bind(S,sockaddr_in(5000,INADDR_ANY));$|=1;print \"hears\\n\";while(recv(S,$b,2000,0)){print \"$b\\n\"}' > /tmp/in 2>&1 &)"


def typed_refusals(res, ask):
    """What the commands refuse, by what they say. Nothing of it changes anything: the last one shows that."""
    for line, word in (("net switch lab", "switch"), ("net plug web none 10", "no such switch"), ("net plug nobody lab 10", ""), ("net plug web lab 0", "4094"),
                       ("net plug web lab 4095", "4094"), ("net trunk web lab 5,5", "4094"), ("net trunk web lab 1,2,3,4,5,6,7,8,9", ""), ("net trunk web lab 10,40", "gateway"),
                       ("net gateway lab 10 10.40.11.1/24 both", "gateway"), ("net gateway lab 40 10.40.10.1/24 both", "overlaps"), ("net gateway lab 40 10.213.7.1/24 both", "overlaps"),
                       ("net gateway lab 40 11.0.0.1/24 both", ""), ("net gateway lab 40 10.40.40.2/24 both", ""), ("net gateway lab 40 10.40.40.1/16 both", ""),
                       ("net ungateway lab 40", "gateway"), ("net unswitch lab", "use"), ("net unuplink", "uplink"), ("net forward 2200 app 22", "already"), ("net forward 2300 db 22", "outside"),
                       ("net forward 2300 loc 22", "outside"), ("net ungateway lab 10", "forward")):
        got = ask(line)
        res.ok(f"refused: {line}", got.strip() != "" and word in got, repr(got.strip()))
    made = [ask(f"net switch s{n}").strip() for n in range(8)]
    res.ok("eight switches, and no ninth", made[:7] == [""] * 7 and "8" in made[7], made)
    for n in range(7):
        ask(f"net unswitch s{n}")
    made = [ask(f"net gateway lab {100 + n} 192.168.{n}.1/24 route").strip() for n in range(14)]
    res.ok("sixteen gateways, and no seventeenth", made[:13] == [""] * 13 and "16" in made[13], made)
    for n in range(13):
        ask(f"net ungateway lab {100 + n}")
    res.ok("each of those could be taken away", all(ask(f"net gateway lab {100 + n} 192.168.{n}.1/24 route").strip() == "" and ask(f"net ungateway lab {100 + n}").strip() == "" for n in (0, 12)))


def shell(res, tmp, nic):
    """The design's example, and beside it a segment that leads nowhere and a private machine."""
    sd, out = UPLINK.demo(), res.out
    peer = outside = None
    args = []
    if nic:
        peer = UPLINK.Peer(tmp, f"{out}/peer.pcap")
        outside = UPLINK.Outside(peer)
        outside.start()
        args = [*peer.args(), "-object", f"filter-dump,id=f,netdev=uplink,file={out}/qemu.pcap"]
    said = open(f"{out}/console.txt", "w")
    try:
        with sd.launch_shell(f"{out}/shell", disk_mib=0, nic=False, smp=7, mem=6144, extra_qemu_args=args, qemu_timeout=900) as (sh, greeting):
            def note(text):
                said.write(text)
                said.flush()

            def ask(line, **more):
                got = sh.ask(line, **more)[0]
                note(f"ratvisor> {line}\n{got}\n")
                return got.replace("volatile, inventory not saved", "").rstrip()    # no refusal: `kept` asks for these words

            if not UPLINK.typed(ask):
                res.block("the switches, typed", "this build's shell has no such command (G2)")
                return
            names = ["web", "app", "db", "loc", "home"]
            for name in names:
                ask(f"vm create {name} 512 1 0")
            for line in ("net switch lab", "net plug web lab 10", "net plug app lab 10", "net plug db lab 20", "net plug loc lab 30", "net gateway lab 10 10.40.10.1/24 both",
                         "net gateway lab 20 10.40.20.1/24 route", "net gateway lab 30 10.40.30.1/24 local", "net forward 2200 web 22", "net forward 2201 web 5000"):
                got = ask(line)
                res.ok(line, got.strip() == "" or not any(word in got for word in ("no such", "refused", "not ")), repr(got.strip()))
            typed_refusals(res, ask)
            if nic:
                res.ok("ratvisor has an address outside", outside.wait(lambda: "192.0.2.15" in ask("net list"), 40))
            for name in names:
                ask(f"vm start {name}", timeout=60)
            for line in ("net plug web lab 20", "net private web", "net trunk web lab 50", "net ungateway lab 20", "net gateway lab 20 10.40.21.1/24 both"):
                got = ask(line)
                res.ok(f"refused while machines run: {line}", got.strip() != "", repr(got.strip()))
            g = UPLINK.Guests(sh, names, note)
            for name in names:
                g.login(name)
            own = {"web": "10.40.10.2", "app": "10.40.10.3", "db": "10.40.20.4", "loc": "10.40.30.5", "home": "10.213.4.2"}
            gate = {"web": "10.40.10.1", "app": "10.40.10.1", "db": "10.40.20.1", "loc": "none", "home": "10.213.4.1"}
            for name in names:
                address, router, server = g.where(name)
                res.ok(f"{name} has its address and its router", (address, router) == (own[name], gate[name]), (address, router, server))
                if nic:
                    res.ok(f"{name}'s name server", server == (gate[name] if name in ("web", "app", "home") else "none"), server)

            def frames():
                """Between the two in one VLAN, whole, and to nobody else."""
                for name in names:
                    g.listen(name, 60)
                web, app, db = (g.mac[name] for name in ("web", "app", "db"))
                for name in ("web", "app"):                                     # the first frame in a new ring can be lost
                    g.at(name, "perl -MSocket -e 'socket(S,2,2,0);setsockopt(S,1,6,1);send(S,\"x\",0,sockaddr_in(9,INADDR_BROADCAST))'")
                g.sends("web", app, None, 1500, 1)
                g.sends("app", web, None, 1500, 2)
                g.sends("web", UPLINK.ALL, None, 700, 3)
                g.sends("web", db, None, 700, 4)
                g.sends("web", app, None, 700, 5, source=db)
                g.sends("home", web, None, 700, 6)
                time.sleep(0.5)
                want = {name: [] for name in names}
                want["app"] = [UPLINK.noted(app, web, None, 1500, 1), UPLINK.noted(UPLINK.ALL, web, None, 700, 3)]
                want["web"] = [UPLINK.noted(web, app, None, 1500, 2)]
                for name in names:
                    got = g.heard(name)
                    res.ok(f"{name} has just the frames that are for it", got == want[name], len(got) if got == want[name] else f"{got}, not {want[name]}")

            frames()
            for name in ("web", "db", "loc", "home"):
                g.at(name, "(perl /tmp/stream serve 7000 > /tmp/served 2>&1 &)")
            time.sleep(1)

            def reaches(a, b, may):
                got = g.at(a, f"perl /tmp/stream send {own[b]} 7000").splitlines()[-1:]
                res.ok(f"{a} {'reaches' if may else 'does not reach'} {b}", got == ["sent 1000000"] if may else got and got[0].startswith("no answer"), got)

            for a, b in (("app", "web"), ("web", "db"), ("db", "web")):
                reaches(a, b, True)
            not_there = (("web", "loc"), ("db", "loc"), ("loc", "web"), ("home", "web"), ("web", "home"), ("db", "home"))
            for a, b in not_there:                                              # each of these takes five seconds: all at once
                g.at(a, f"(perl /tmp/stream send {own[b]} 7000 > /tmp/to.{b} 2>&1 &)")
            for a, b in not_there:
                said_so = lambda: g.at(a, f"cat /tmp/to.{b}").splitlines()[-1:]
                soon = time.monotonic() + 30
                while not (got := said_so()) and time.monotonic() < soon:
                    time.sleep(0.5)
                res.ok(f"{a} does not reach {b}", got and got[0].startswith("no answer"), got)
            served = {name: sorted(g.at(name, "cat /tmp/served").splitlines()) for name in ("web", "db", "loc", "home")}
            res.ok("each had all of it, from the sender's own address", served == {"web": ["10.40.10.3 1000000 same", "10.40.20.4 1000000 same"], "db": ["10.40.10.2 1000000 same"], "loc": [], "home": []}, served)
            for name in names:
                want = "whole" if nic and name in ("web", "app", "home") else "nothing"
                got = g.at(name, UPLINK.WORD.replace("MARK", name.ljust(4, "_")))
                res.ok(f"{name} {'is' if want == 'whole' else 'is not'} outside", got == want, got)
            if nic:
                heard = lambda: g.at("web", "cat /tmp/in").split()

                def hears():
                    g.at("web", HEAR)
                    res.ok("web listens", outside.wait(lambda: heard() == ["hears"], 15))

                hears()
                peer.send(outside.packet(9999, outside.LEASE, 2201, b"forwarded"))
                res.ok("a forward brings it to web", outside.wait(lambda: heard() == ["hears", "forwarded"], 5), heard())
                marks = {u[3][:4].decode() for u in outside.udp}
                res.ok("only those three were on the wire", marks == {"web_", "app_", "home"}, sorted(marks))
                senders = {(f[6:12], f[26:30]) for f in outside.frames if f[12:14] == b"\x08\0" and f[26:30] != bytes(4)}
                res.ok("and as ratvisor's own card and address", senders == {(UPLINK.MAC, outside.LEASE)}, senders)

            res.ok("db's cable is in", g.carrier("db") == "1")
            ask("net unplug db")
            time.sleep(1)
            res.ok("unplugged while it runs: db's cable is out", g.carrier("db") == "0")
            res.ok("and web's is in", g.carrier("web") == "1")
            reaches("web", "db", False)
            ask("vm stop db")
            ask("net plug db lab 20")
            ask("vm start db", timeout=60)
            g.login("db")
            res.ok("plugged in again, it has its address", g.where("db")[:2] == [own["db"], gate["db"]])
            g.at("db", "(perl /tmp/stream serve 7000 > /tmp/served 2>&1 &)")
            time.sleep(0.5)
            reaches("web", "db", True)
            if nic:
                ask("vm stop web")
                peer.send(outside.packet(9999, outside.LEASE, 2201, b"stopped"))
                ask("vm start web", timeout=60)
                g.login("web")
                g.where("web")
                hears()
                peer.send(outside.packet(9999, outside.LEASE, 2201, b"again"))
                res.ok("a forward outlasts a stop, and has nothing of what came meanwhile", outside.wait(lambda: heard() == ["hears", "again"], 5), heard())
            for name in names:
                ask(f"vm stop {name}")
            for line in ("net unforward 2200", "net unforward 2201", "net ungateway lab 10", "net ungateway lab 20", "net ungateway lab 30", *[f"net private {name}" for name in names], "net unswitch lab"):
                got = ask(line)
                res.ok(line, got.strip() == "" or "not" not in got, repr(got.strip()))
    finally:
        if nic:
            outside.over.set()
            outside.join()
            peer.close()
        said.close()


def kept(res, tmp, nic):
    """What the drive has of it: the same after QEMU was killed, and after `system reboot`. Without an area nothing is kept, and that is said."""
    made = ("vm create web 512 1 0", "vm create db 512 1 0", "vm create home 512 1 0", "net switch lab", "net switch spare", "net plug web lab 10", "net trunk home spare 5,6",
            "net plug db lab 20", "net gateway lab 10 10.40.10.1/24 both", "net gateway lab 20 10.40.20.1/24 route", "net forward 2201 web 5000")
    cards = ((UPLINK.MAC, True),) if nic else ()
    os.environ["REBOOT"] = "1"                                                  # or QEMU ends when the machine is reset

    def disk(name):
        path = f"{tmp}/{name}.raw"
        subprocess.run([sys.executable, f"{UPLINK.ROOT}/tools/volumes.py", "make", path, "128"], check=True, capture_output=True)
        return path

    def listed(ask):
        return [ask("net switches"), ask("net ports"), [line for line in ask("net list").splitlines() if line.startswith("port ")]]

    def again(sh):
        sh.note("ratvisor> system reboot\n")
        sh.send_keys("system reboot")
        sh.io.sendall(b"\r")
        sh.wait_boot()

    try:
        area = disk("kept")
        with UPLINK.started(res, tmp, "kept-made", area, cards) as (sh, _):
            ask = sh.asked
            if not UPLINK.typed(ask):
                res.block("the drive keeps the switches", "this build's shell has no such command (G2)")
                return
            ask("stor format", timeout=60)
            for line in made:
                got = ask(line, timeout=60)
                res.ok(f"kept: {line}", "volatile" not in got and "not saved" not in got, repr(got.strip()))
            was = listed(ask)
            res.ok("there is something to keep", "lab" in was[0] and "spare" in was[0] and "web" in was[1] and len(was[2]) == 1, was)
        with UPLINK.started(res, tmp, "kept-again", area, cards) as (sh, peers):
            ask = sh.asked
            res.ok("the same after QEMU was killed", listed(ask) == was, listed(ask))
            again(sh)
            res.ok("the same after system reboot", listed(ask) == was, listed(ask))
            outside = UPLINK.Outside(peers[0]) if nic else None
            try:
                if nic:
                    outside.start()
                    res.ok("ratvisor has an address outside", outside.wait(lambda: "192.0.2.15" in ask("net list"), 40))
                    peers[0].send(outside.packet(9999, outside.LEASE, 2201, b"stopped"))
                g = UPLINK.Guests(sh, ["web", "db"], sh.note)
                for name in ("web", "db"):
                    ask(f"vm start {name}", timeout=60)
                for name, own, gate in (("web", "10.40.10.2", "10.40.10.1"), ("db", "10.40.20.3", "10.40.20.1")):
                    g.login(name)
                    res.ok(f"{name} has its address and router again", g.where(name)[:2] == [own, gate], g.where(name))
                g.at("db", "(perl /tmp/stream serve 7000 > /tmp/served 2>&1 &)")
                time.sleep(1)
                got = g.at("web", "perl /tmp/stream send 10.40.20.3 7000").splitlines()[-1:]
                res.ok("web reaches db over the router", got == ["sent 1000000"], got)
                if nic:
                    heard = lambda: g.at("web", "cat /tmp/in").split()
                    g.at("web", HEAR)
                    res.ok("web listens", outside.wait(lambda: heard() == ["hears"], 15))
                    peers[0].send(outside.packet(9999, outside.LEASE, 2201, b"again"))
                    res.ok("the forward leads to it again, and nothing of before it ran", outside.wait(lambda: heard() == ["hears", "again"], 5), heard())
            finally:
                if nic:
                    outside.over.set()
                    outside.join()
        with UPLINK.started(res, tmp, "volatile", disk("volatile"), cards) as (sh, _):
            ask = sh.asked
            for line in made:
                got = ask(line.replace(" 512 ", " 256 "))
                if line.startswith("net "):
                    res.ok(f"without an area: {line}", "volatile, inventory not saved" in got, repr(got.strip()))
            now = listed(ask)
            res.ok("it is there", "lab" in now[0] and len(now[2]) == 1, now)
            again(sh)
            now = listed(ask)
            res.ok("and gone after system reboot", "lab" not in now[0] and "web" not in now[1] and now[2] == [], now)
    finally:
        del os.environ["REBOOT"]


# ---------------------------------------------------------------------------------------------------------------------------
# What the others leave out: an area of 0.1, a place without a machine or memory, a switch made again, a cold copy, keys while frames
# flood, a change that the drive does not take, and the way out of ratvisor while it bridges.
# ---------------------------------------------------------------------------------------------------------------------------

# In a machine: `flood SOURCE SECONDS PAUSE` sends frames of 1400 bytes to all, as fast as it can or with that pause after each, and says how many went.
FLOOD = r"""use strict; use warnings; my ($card) = grep { $_ ne "lo" } map { s{.*/}{}r } glob "/sys/class/net/e*";
open(my $i, "<", "/sys/class/net/$card/ifindex"); my $index = <$i> + 0; socket(my $s, 17, 3, 0) or die "socket: $!";
my $to = pack("S n i x12", 17, 0x88b6, $index); my $frame = ("\xff" x 6) . pack("H12 n", $ARGV[0], 0x88b6) . ("x" x 1386);
my $end = time + $ARGV[1]; my $n = 0; while (time < $end) { for (1 .. $ARGV[2] ? 1 : 64) { $n++ if defined send($s, $frame, 0, $to) } select(undef, undef, undef, $ARGV[2]) if $ARGV[2] } print "$n\n";
"""
KEYS = "thequickbrownfoxjumpsoverlazydogs"


@contextlib.contextmanager
def running(res, tmp, name, disk, usb=False, mem=4096, served=None, efi=None, card=()):
    """ratvisor with that drive, which outlasts it: an NVMe drive, or with `usb` a stick beside a keyboard on a controller that ratvisor drives. `card`: another model of card,
    and its address. At the end QEMU is killed."""
    d = Path(tempfile.mkdtemp(prefix="o-", dir=tmp))
    peer = UPLINK.Peer(d, f"{res.out}/{name}-peer.pcap")
    args = ["-qmp", f"unix:{d}/qmp,server=on,wait=off"] + (["-blockdev", f"driver=nbd,server.type=unix,server.path={served},node-name=vms"] if served else ["-drive", f"if=none,id=vms,file={disk},format=raw"])
    args += ["-device", "qemu-xhci,id=usb", "-device", "usb-storage,bus=usb.0,drive=vms", "-device", "usb-kbd,bus=usb.0"] if usb else ["-device", "nvme,drive=vms,serial=scratch"]
    args += peer.args(*card)
    try:
        with open(f"{res.out}/{name}-console.txt", "w") as said, UPLINK.demo().launch_shell(
                f"{res.out}/{name}", disk_mib=0, nic=False, smp=6, mem=mem, extra_qemu_args=args, qemu_timeout=600, env_overrides={"REBOOT": "1", **({"EFI": efi} if efi else {})}) as (sh, _):
            def note(text):
                said.write(text)
                said.flush()

            def ask(line, **more):
                got = sh.ask(line, **more)[0]
                note(f"ratvisor> {line}\n{got}\n")
                return got

            sh.asked, sh.note, sh.qmp, sh.peer = ask, note, UPLINK.Qmp(f"{d}/qmp"), peer
            pid = struct.unpack("3i", sh.qmp.s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
            try:
                yield sh
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
    finally:
        peer.close()


def area(tmp, name, level=2):
    """A drive of 256 MiB whose area is as 0.1 made it, or has an empty inventory."""
    path = f"{tmp}/{name}.raw"
    for line in (["make", path, "256"], ["format", path, *["--v2"][:level - 1]]):
        subprocess.run([sys.executable, f"{UPLINK.ROOT}/tools/volumes.py", *line], check=True, capture_output=True)
    return path


def soon(what, seconds=30):
    end = time.monotonic() + seconds
    while not (got := what()) and time.monotonic() < end:
        time.sleep(0.5)
    return got


def says(res, ask, what, *lines, never=()):
    """Whether `net status` and `system report` both have these lines, whole, and neither has a line with any of `never` in it. The lines are the test's own: the two commands could be wrong alike."""
    for command in ("net status", "system report"):
        got = ask(command, timeout=60)
        there = [line.rstrip() for line in got.splitlines()]
        missing, wrong = [line for line in lines if line not in there], [word for word in never if word in got]
        res.ok(f"{what}: {command} says so", not missing and not wrong, f"not there: {missing}; there: {wrong}; {got!r}" if missing or wrong else "")


def frames_of(text):
    """The two numbers of frames in what `net status` says of an uplink: refused from the wire, and lost on the way to it."""
    return [int(n) for n in re.findall(r"^  frames (?:refused from|lost on the way to) the wire since the start: (\d+)\r?$", text, re.M)]


def reaches(g, a, own, may, res, what):
    """Whether machine `a` can send a million bytes to that address."""
    got = g.at(a, f"perl /tmp/stream send {own} 7000").splitlines()[-1:]
    res.ok(what, got == ["sent 1000000"] if may else got and got[0].startswith("no answer"), got)


def serves(g, name):
    g.at(name, "(perl /tmp/stream serve 7000 > /tmp/served 2>&1 &)")
    time.sleep(1)


def floods(g, name, seconds, pause=0):
    packed = base64.b64encode(gzip.compress(FLOOD.encode(), 9)).decode()
    g.at(name, f"echo {packed} | base64 -d | gunzip > /tmp/flood; (perl /tmp/flood {g.mac[name].hex()} {seconds} {pause} > /tmp/flooded 2>&1 &)")


def old_area(res, tmp):
    """On an area of 0.1 the switches work and are kept nowhere, which is said; it has no uplink, and its volumes are as they were."""
    print("== an area of 0.1 ==")
    disk = area(tmp, "old", 1)
    with running(res, tmp, "old", disk) as sh:
        ask = sh.asked
        ask("stor create data 4")
        ask("stor write data 3 as it was")
        for line in ("vm create web 512 1 0", "vm create app 512 1 0", "net switch lab", "net plug web lab 10", "net plug app lab 10"):
            got = ask(line)
            if line.startswith("net "):
                res.ok(f"an area of 0.1: {line}", "volatile, inventory not saved" in got, repr(got.strip()))
        got = ask("net uplink lab access 10")
        res.ok("no uplink on it, and why", "v1 area, use stor upgrade" in got and "uplink" not in ask("net status"), repr(got))
        ask("net gateway lab 10 10.40.10.1/24 both")
        g = UPLINK.Guests(sh, ["web", "app"], sh.note)
        for name in ("web", "app"):
            ask(f"vm start {name}", timeout=60)
        for name, own in (("web", "10.40.10.2"), ("app", "10.40.10.3")):
            g.login(name)
            res.ok(f"{name} has its address", g.where(name)[:2] == [own, "10.40.10.1"])
        serves(g, "app")
        reaches(g, "web", "10.40.10.3", True, res, "web reaches app at the switch")
        got = ask("stor upgrade")
        res.ok("no upgrade while there is a volatile switch", "not done" in got, repr(got))
        sh.send_keys("system reboot")
        sh.io.sendall(b"\r")
        sh.wait_boot()
        now = [ask("net switches"), ask("vm list"), ask("stor read data 3")]
        res.ok("after system reboot they are gone, and the volume is as it was", "lab" not in now[0] and "web" not in now[1] and "as it was" in now[2], now)
        ask("stor upgrade", timeout=60)
        got = ask("net switch lab")
        res.ok("once it is upgraded a switch is kept", "volatile" not in got, repr(got))
    with running(res, tmp, "old-again", disk) as sh:
        res.ok("it is there after QEMU was killed", "switch lab" in sh.asked("net switches"))


def again(res, tmp):
    """A switch made again with the same name, a cold copy of a machine that runs, one without memory, and the lines of `system report`."""
    print("== made again, copied, and without a place ==")
    disk = area(tmp, "again")
    sys.path.insert(0, f"{UPLINK.ROOT}/tools")
    import inventory
    import volumes

    def ids():
        return {name: number for number, name in inventory.Inventory(volumes.Area(disk)).graph.switches.items()}

    with running(res, tmp, "again-made", disk) as sh:
        ask = sh.asked
        for line in ("vm create web 512 1 8", "vm create big 2048 1 0", "net switch lab", "net switch old", "net plug web lab 10", "net plug big lab 10", "net gateway lab 10 10.40.10.1/24 both",
                     "net forward 2201 web 5000", "net forward 2202 big 5000"):
            ask(line, timeout=60)
        report = ask("system report").splitlines()
        res.ok("system report has the switches and gateways as `net switches` has them", report[report.index("switches:") + 1:report.index("forwards:")] == ask("net switches").splitlines(), report[-12:])
        res.ok("and the ports of the machines", any("its port is lab access 10" in x for x in report), report)
        got = ask("net unswitch old") + ask("net switch old")
        res.ok("a switch deleted and made again", got.strip() == "", repr(got))
        got = ask("vm clone web copy cold", timeout=60)
        ports = ask("net ports")
        cards = re.findall(r"card ([0-9a-f:]{17})", ports)
        res.ok("a cold copy has the port, and a card of its own", re.search(r"copy: lab access 10", ports) and len(set(cards)) == len(cards) == 3, ports)
        res.ok("and nothing leads to it from outside", "copy" not in ask("net list"), ask("net list"))
        first = ids()
        ask("net unswitch old")
        ask("net switch old")
        second = ids()
        res.ok("on the drive it is another switch each time", first["old"] != second["old"] and first["lab"] == second["lab"], (first, second))
    with running(res, tmp, "again-small", disk) as sh:
        ask, peer = sh.asked, sh.peer
        outside = UPLINK.Outside(peer)
        outside.start()
        try:
            res.ok("ratvisor has an address outside", outside.wait(lambda: "192.0.2.15" in ask("net list"), 60))
            got = ask("vm start big", timeout=60)
            res.ok("a machine for which there is no memory does not start", "memory" in got and "big: stopped" in ask("vm list"), repr(got))
            g = UPLINK.Guests(sh, ["web", "big", "copy"], sh.note)
            for name in ("web", "copy"):
                ask(f"vm start {name}", timeout=60)
            for name, own in (("web", "10.40.10.2"), ("copy", "10.40.10.4")):
                g.login(name)
                res.ok(f"{name} has an address of its own", g.where(name)[:2] == [own, "10.40.10.1"])
            serves(g, "copy")
            reaches(g, "web", "10.40.10.4", True, res, "web reaches the copy")
            reaches(g, "web", "10.40.10.3", False, res, "and not the one without memory")
            g.sends("web", UPLINK.ALL, None, 700, 1)
            before = len(outside.frames)
            for port in (2201, 2202):
                peer.send(outside.packet(9999, outside.LEASE, port, b"hello"))
            time.sleep(1)
            line = re.search(r"big: lab access 10\n.*", ask("net ports"))
            res.ok("its port is there, and shut", line and ", shut," in line[0], line and line[0])
            g.at("web", HEAR)
            res.ok("web listens", outside.wait(lambda: g.at("web", "cat /tmp/in").split() == ["hears"], 15))
            peer.send(outside.packet(9999, outside.LEASE, 2202, b"nobody"), outside.packet(9999, outside.LEASE, 2201, b"forwarded"))
            res.ok("web has what is for it, and nothing for the other", outside.wait(lambda: g.at("web", "cat /tmp/in").split() == ["hears", "forwarded"], 5), len(outside.frames) - before)
        finally:
            outside.over.set()
            outside.join()


def typed_keys(sh, keys):
    """Types them on the USB keyboard, eight in a second: what the shell shows of them, and how long each took in ms."""
    prompt, took, shown = "\r\x1b[Kratvisor> ", [], ""
    sh.drain_nowait()
    sh._raw = ""
    start, sent = time.monotonic(), []

    def look(until):
        nonlocal shown
        while (left := until - time.monotonic()) > 0:
            if not sh.hear(left):
                continue
            at = sh._raw.rfind(prompt)
            line = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", sh._raw[at + len(prompt):]).split("\r")[0].strip() if at >= 0 else shown
            took.extend((time.monotonic() - sent[i]) * 1000 for i in range(len(shown), min(len(line), len(sent))))
            shown = line if len(line) > len(shown) else shown

    for i, key in enumerate(keys):
        look(start + i * 0.125)
        sent.append(time.monotonic())
        sh.qmp("send-key", keys=[{"type": "qcode", "data": key}], **{"hold-time": 60})
    end = time.monotonic() + 20
    while len(shown) < len(keys) and time.monotonic() < end:
        look(time.monotonic() + 0.25)
    sh.io.sendall(b"\x15")
    look(time.monotonic() + 1)
    return shown[:len(keys)], sorted(took)


def flooded(res, tmp):
    """A USB keyboard, the serial line and a machine's console while two machines and the wire send as much as they can to all."""
    print("== keys while frames flood ==")
    names, ends = ["web", "app", "db"], threading.Event()
    with running(res, tmp, "flood", area(tmp, "flood"), usb=True, mem=5120) as sh:
        ask, peer = sh.asked, sh.peer
        res.ok("ratvisor drives the keyboard", "a keyboard" in ask("system usb"))
        for line in (*[f"vm create {name} 512 1 0" for name in names], "net switch lab", *[f"net plug {name} lab 10" for name in names], "net uplink lab access 10"):
            ask(line, timeout=60)
        res.ok("the way outside is open", soon(lambda: re.search(r"uplink: .*: open", ask("net status"))))
        g = UPLINK.Guests(sh, names, sh.note)
        for name in names:
            ask(f"vm start {name}", timeout=60)
        for name in names:
            g.login(name)

        def got():
            return int(g.at("db", "cat /sys/class/net/e*/statistics/rx_packets").splitlines()[-1])

        def rate():
            a, t = got(), time.monotonic()
            time.sleep(2)
            return (got() - a) / (time.monotonic() - t)

        def wire():
            """The wire's part: it sends what the card takes, and lets go of what comes."""
            data, peer.came, peer.gave = UPLINK.ALL + UPLINK.WEB + b"\x88\xb6" + b"y" * 1386, 0, 0
            peer.s.setblocking(False)
            while not ends.is_set():
                for _ in range(32):
                    with contextlib.suppress(BlockingIOError, ConnectionRefusedError):
                        peer.s.sendto(data, peer.nic)
                        peer.gave += 1
                    with contextlib.suppress(BlockingIOError):
                        peer.came += len(peer.s.recv(65536)) > 0
                time.sleep(0.002)

        quiet, first = rate(), got()
        shown, took = typed_keys(sh, KEYS)
        res.ok("with no flood: every key is shown, in order", shown == KEYS, f"{shown}, {took[len(took) // 2]:.0f} ms in the middle, {took[-1]:.0f} at worst" if took else shown)
        for name in ("web", "app"):
            floods(g, name, 90)
        sender = threading.Thread(target=wire, daemon=True)
        sender.start()
        try:
            loud = rate()
            res.ok("it is a flood: db gets a thousand frames a second and more, and before it nearly none", loud > 1000 and quiet < 20, f"{quiet:.0f}, then {loud:.0f}")
            shown, took = typed_keys(sh, KEYS)
            res.ok("while they flood: every key is shown, in order", shown == KEYS, f"{shown}, {took[len(took) // 2]:.0f} ms in the middle, {took[-1]:.0f} at worst" if took else shown)
            res.ok("and within a second", took and took[-1] < 1000, f"{took[-1]:.0f} ms" if took else "none")
            t = time.monotonic()
            res.ok("a console answers", g.at("db", "echo $((6 * 7))") == "42", f"{(time.monotonic() - t) * 1000:.0f} ms")
            still = rate()
            res.ok("it is still a flood after that", still > 1000 and peer.came > 1000 and peer.gave > 1000, f"{still:.0f}; the wire had {peer.came} and sent {peer.gave}")
        finally:
            ends.set()
            sender.join()
            peer.s.settimeout(5)
        all_sent = peer.gave
        for name in ("web", "app"):
            sent = soon(lambda: g.at(name, "cat /tmp/flooded"), 120)
            res.ok(f"{name} says how many it sent", sent and sent.isdigit() and int(sent) > 1000, sent)
            all_sent += int(sent) if sent and sent.isdigit() else 0
        res.ok("once they stop, db gets nearly none again", soon(lambda: rate() < 20, 20))
        # Each frame is for all, so db is to have it once, or not at all if its ring was full. 500 is for what machines send by themselves in these minutes.
        has = got() - first
        res.ok("db got at most 500 frames more in all than web, app and the wire sent together (what machines send by themselves is not counted there)", 1000 < has <= all_sent + 500, f"{has}, and {all_sent} sent")


def build_after(where):
    """tools/efi/after.c with this build's shell in it, as a file that the ESP can have."""
    out = f"{where}/after.efi"
    subprocess.run(["gcc", "-Os", "-Wall", "-Wextra", "-Werror", "-ffreestanding", "-fno-stack-protector", "-fpic", "-mno-red-zone", "-mgeneral-regs-only", "-fno-asynchronous-unwind-tables", "-fcf-protection=none",
                    "-fno-ident", f'-DSHELL="{UPLINK.ROOT}/build/ratvisor-shell.efi"', "-c", f"{UPLINK.ROOT}/tools/efi/after.c", "-o", out + ".o"], check=True)
    subprocess.run(["objcopy", "-R", ".note.GNU-stack", "-R", ".note.gnu.property", out + ".o"], check=True)
    subprocess.run(["ld", "-m", "i386pep", "--subsystem", "10", "-e", "efi_main", "--enable-reloc-section", "-o", out, out + ".o"], check=True)
    return os.path.relpath(out, f"{UPLINK.ROOT}/build")


def left(res, tmp):
    """`system boot` while a switch has the card: the bridge is over with the last word of the shell, and the next system finds a card that is stopped, which it can use."""
    print("== system boot with a bridge ==")
    with running(res, tmp, "left", area(tmp, "left"), mem=6144, efi=build_after(tmp)) as sh:
        ask, peer = sh.asked, sh.peer
        log, = Path(res.out, "left").glob("work-*/serial.log")                  # all of it: `sh` drops what it has answered from
        for line in ("vm create web 512 1 0", "vm create app 512 1 0", "net switch edge", "net plug web edge 10", "net plug app edge 10", "net uplink edge trunk 10"):
            ask(line, timeout=60)
        res.ok("the way outside is open", soon(lambda: re.search(r"uplink: .*: open", ask("net status"))))
        # Without its cable it waits, which is no fault of the card; and with it, it opens by itself.
        sh.qmp("set_link", name="uplink", up=False)
        got = soon(lambda: next((now for now in [ask("net status")] if "waits for a link" in now), None))
        res.ok("without its cable it waits for a link, and nothing is said to be wrong", got and "unavailable" not in got and "in doubt" not in got, got or ask("net status"))
        sh.qmp("set_link", name="uplink", up=True)
        res.ok("and it opens again with it", soon(lambda: re.search(r"uplink: .*: open", ask("net status"))))
        g = UPLINK.Guests(sh, ["web", "app"], sh.note)
        for name in ("web", "app"):
            ask(f"vm start {name}", timeout=60)
            g.login(name)
        UPLINK.warm(g, ("web", "app"))
        peer.get(0.2)
        g.sends("web", UPLINK.FAR, None, 700, 1)
        ours = [f for f in peer.get(1) if f[:6] == UPLINK.FAR]
        res.ok("web is on the wire", ours == [UPLINK.marked(UPLINK.FAR, g.mac["web"], 10, 700, 1)], len(ours))
        # Something of a machine is always under way: a frame to all, every 10 ms.
        floods(g, "web", 300, 0.01)
        before = [f for f in peer.get(1, 50) if f[6:12] == g.mac["web"]]
        res.ok("and goes on sending", len(before) > 10, len(before))
        sh.send_keys("system boot")
        sh.io.sendall(b"\r")
        # The wire goes on as if nobody had left: a frame for every station, and one for web, a hundred times a second each.
        frames, end, gone = [], time.monotonic() + 60, None
        peer.s.settimeout(0.05)
        while time.monotonic() < end and "sent\r\n" not in sh._raw.partition("leaving the shell")[2]:
            sh.hear(0)
            if gone is None and "leaving the shell" in sh._raw:
                gone = time.monotonic()
                end = gone + 300                                                # the firmware takes its time, without a bridge too: 2 minutes on a busy host
                peer.get(0.3, 200)                                              # what was on the wire by then
            with contextlib.suppress(TimeoutError):                             # QEMU leaves them where they are, once the card takes none
                peer.send(b"\xff" * 6 + UPLINK.FAR + b"\x88\xb5" + b"ping" * 20, UPLINK.marked(g.mac["web"], UPLINK.FAR, 10, 700, 1))
            frames += peer.get(0.01, 1) if gone is not None else []
        frames += peer.get(1)
        said = sh._raw.partition("leaving the shell")[2]
        sh.note(sh._raw)
        res.ok("ratvisor leaves the shell", gone is not None, sh._raw[-200:])
        looks = [[int(n, 16) for n in re.findall(r" ([0-9a-f]{8})\b", line)] for line in re.findall(r"after: receives [^\r\n]*", log.read_text("latin-1"))][:3]     # the firmware may start it once more
        res.ok("the next system finds a card that neither receives nor sends", len(looks) == 3 and all(look[0] & 2 == look[1] & 2 == 0 for look in looks), looks)
        res.ok("which is as it was before ratvisor: its rings, their addresses, its interrupts, its driver", len(looks) == 3 and looks[1][:8] == looks[0][:8], looks[:2])
        res.ok("nor does it take or send a frame in the 3 s after, with the wire full of them", len(looks) == 3 and looks[2][8:] == [0, 0], looks[2:])
        res.ok("no frame of a machine is on the wire after that", gone is not None and not [f for f in frames if f[6:12] in g.mac.values()], len(frames))
        res.ok("the next system sends with it: that frame, as the card itself and without a tag, and no other", [f[:19] for f in frames] == [b"\2\0\0\0\0\x99" + UPLINK.MAC + b"\x88\xb5after"], [f[:19].hex() for f in frames[:5]])


def untaken(res, tmp):
    """A change of the switches that the drive fails at, with the way outside open: the selector is written, or it is not. Nothing goes through until it is known which, and then the shell has what the drive has."""
    print("== a change of the switches that the drive fails at, with an uplink ==")
    first = area(tmp, "untaken")
    sys.path.insert(0, f"{UPLINK.ROOT}/tools")
    import volumes
    with running(res, tmp, "untaken-made", first) as sh:
        for line in ("vm create web 512 1 0", "net switch edge", "net plug web edge 10", "net uplink edge access 10"):
            sh.asked(line, timeout=60)
    for done in (False, True):
        what, name = f"a change that is {'' if done else 'not '}on the drive", f"untaken-{'d' if done else 'n'}"
        copy = f"{tmp}/{name}.raw"
        shutil.copyfile(first, copy)
        drive = UPLINK.Drive(f"{tmp}/{name}.sock", copy, volumes.Area(first).start + 1)
        with running(res, tmp, name, copy, served=drive.at) as sh:
            ask, peer = sh.asked, sh.peer
            is_open = lambda: re.search(r"uplink: .*: open", ask("net status")) is not None
            res.ok(f"{what}: the way is open first", soon(is_open))
            g = UPLINK.Guests(sh, ["web"], sh.note)
            ask("vm start web", timeout=60)
            g.login("web")
            UPLINK.warm(g, ["web"])
            foreign = lambda: [f for f in peer.get(1) if f[:6] == UPLINK.FAR]
            peer.get(0.2)
            g.sends("web", UPLINK.FAR, None, 700, 1)
            res.ok(f"{what}: a frame goes out", len(foreign()) == 1)
            drive.arm(1, done)
            got = ask("net switch new", timeout=120)
            res.ok(f"{what}: it is not said to be done", drive.failed and got.strip() != "", repr(got))
            res.ok(f"{what}: the way is shut", not is_open())
            says(res, ask, f"{what}: ratvisor stopped the card itself", "  something was in doubt: it is looked at again every few seconds", "ratvisor stopped the network card, and nothing goes through it",
                 "  its role: set to bridge, access; now stopped", "ratvisor:   its device and vendor 0000000010c98086", never=("did not start", "drives the network card", ": open", "the router has given"))
            was = frames_of(ask("net status"))
            g.sends("web", UPLINK.FAR, None, 700, 2)
            res.ok(f"{what}: nothing goes out", foreign() == [])
            now = frames_of(ask("net status"))
            res.ok(f"{what}: and the frame is counted as lost, not as refused", len(was) == len(now) == 2 and now[0] == was[0] and now[1] > was[1], f"{was}, then {now}")
            got = ask("net unuplink")
            res.ok(f"{what}: and no other change is taken", got.strip() != "" and "edge access 10" in ask("net status"), repr(got))
            drive.heal()
            res.ok(f"{what}: once the drive answers, the way opens again", soon(is_open, 60))
            says(res, ask, f"{what}: and the card has its role again", "ratvisor drives the network card", "  its role: set to bridge, access; now bridge, access", never=("in doubt", "stopped the network card"))
            res.ok(f"{what}: the switch is {'there' if done else 'not there'}", ("switch new" in ask("net switches")) == done)
            g.sends("web", UPLINK.FAR, None, 700, 3)
            came = foreign()
            res.ok(f"{what}: what is sent now goes out, and nothing of before", came == [UPLINK.marked(UPLINK.FAR, g.mac["web"], None, 700, 3)], len(came))
        told = subprocess.run([sys.executable, f"{UPLINK.ROOT}/tools/inventory.py", "check", copy], capture_output=True, text=True)
        res.ok(f"{what}: the inventory is in order", told.returncode == 0 and "pending" not in told.stdout, told.stdout + told.stderr)


def words(res, tmp):
    """What `net status` and `system report` say of the card: its role as it was set and as it is, its kind, its link, and how many frames were refused and lost."""
    print("== what is said of the card ==")
    disk, kind, runs = area(tmp, "words"), "ratvisor:   its device and vendor 0000000010c98086", "ratvisor drives the network card"
    with running(res, tmp, "words", disk) as sh:
        ask, peer = sh.asked, sh.peer
        linked = lambda: "its link: up" in ask("net status")                    # the card is reset for a new role, and then its link takes a moment
        res.ok("the card has a link", soon(linked))
        says(res, ask, "NAT", runs, "  its role: set to NAT; now NAT", kind, "  its link: up", "  the router has given no address yet", never=("uplink: ", "frames refused"))
        for line in ("vm create web 512 1 0", "net switch edge", "net plug web edge 10", "net uplink edge trunk 10,20"):
            ask(line, timeout=60)
        is_open = lambda: re.search(r"uplink: .*: open", ask("net status"))
        res.ok("the way outside is open", soon(is_open))
        trunk = "  its role: set to bridge, trunk; now bridge, trunk"
        says(res, ask, "a trunk", "uplink: edge trunk 10,20: open", runs, trunk, kind, "  its link: up", "  frames refused from the wire since the start: 0", "  frames lost on the way to the wire since the start: 0", never=("in doubt", "the router has given"))
        # Of these the trunk refuses the ones without a tag, and those of a VLAN that it does not have. No machine runs, so nothing is lost.
        good, bare, other = (UPLINK.marked(UPLINK.ALL, UPLINK.FAR, tag, 700, 1) for tag in (10, None, 30))
        peer.send(*[bare] * 7, *[good] * 4, *[other] * 5)
        soon(lambda: frames_of(ask("net status"))[:1] == [12], 10)
        time.sleep(1)
        says(res, ask, "12 of 16 frames refused", "  frames refused from the wire since the start: 12", "  frames lost on the way to the wire since the start: 0")
        sh.qmp("set_link", name="uplink", up=False)
        soon(lambda: "waits for a link" in ask("net status"))
        says(res, ask, "a trunk without its cable", "uplink: edge trunk 10,20: waits for a link", runs, trunk, kind, "  its link: down", never=("unavailable:", "in doubt", "did not start"))
        sh.qmp("set_link", name="uplink", up=True)
        res.ok("it opens again with it", soon(is_open))
        ask("net unuplink", timeout=60)
        res.ok("the card has a link again", soon(linked))
        says(res, ask, "NAT again", runs, "  its role: set to NAT; now NAT", kind, "  its link: up", never=("uplink: ",))
        ask("net uplink edge access 10", timeout=60)
        res.ok("the way outside is open as an access port", soon(is_open))
        says(res, ask, "an access port", "uplink: edge access 10: open", runs, "  its role: set to bridge, access; now bridge, access", kind, "  its link: up",
             "  frames refused from the wire since the start: 12", never=("the router has given",))        # the counters are not the uplink's, and go on
    unused = "  its role: set to bridge, access; now not used"
    with running(res, tmp, "words-other", disk, card=("igb", UPLINK.OTHER)) as sh:
        says(res, sh.asked, "another station", "uplink: edge access 10: unavailable", "uplink unavailable: another card, or one that does not answer", "ratvisor does not use the network card", unused, kind,
             "  its link: up", never=("did not start", runs, "the router has given"))
    with running(res, tmp, "words-firmware", disk, card=("virtio-net-pci",)) as sh:
        says(res, sh.asked, "the firmware's card", "uplink: edge access 10: unavailable", "bridge requires a supported direct NIC", "the firmware drives the network card", unused,
             "  its device and its link: only the firmware knows them", never=("did not start", runs, "its device and vendor"))


ODD = {"old": old_area, "again": again, "keys": flooded, "boot": left, "doubt": untaken, "words": words}


def main():
    ask = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ask.add_argument("out", type=Path)
    ask.add_argument("--local", action="store_true", help="the switches between machines, without a card outside")
    ask.add_argument("--shell", action="store_true", help="the same with the shell's commands and Linux, in QEMU")
    ask.add_argument("--part", choices=("run", "kept", *ODD), help="with --shell: only what the machines see, only what the drive keeps, or one of the odd cases (needs a card)")
    ask.add_argument("--no-nic", action="store_true", help="with --shell: without a network card")
    ask.add_argument("--tree", type=Path, default=Path(__file__).resolve().parent.parent, help="another checkout that is built")
    ask.add_argument("--again", choices=CRATES, help="compile this crate and those after it again, and take only the others from the build")
    ask.add_argument("--rounds", type=int, default=600, help="how many frames of any kind")
    ask.add_argument("--seed", type=int, default=20)
    args = ask.parse_args()
    if args.local == args.shell:
        ask.error("either --local or --shell")
    out = args.out.resolve()
    if out.exists():
        sys.exit(f"net-switch.py: {out} is there already")
    out.mkdir(parents=True)
    if args.shell:
        UPLINK.ROOT = str(args.tree.resolve())
        results = UPLINK.Results(str(out))
        tmp = tempfile.mkdtemp(prefix="switch-", dir=os.environ.get("TMPDIR", "/tmp"))             # sockets have short names
        try:
            if args.part in (None, "run"):
                shell(results, tmp, not args.no_nic)
            if args.part in (None, "kept"):
                kept(results, tmp, not args.no_nic)
            for name, case in ODD.items():
                if args.part in (None, name) and not args.no_nic:
                    case(results, tmp)
        except Exception as e:
            traceback.print_exc()
            results.ok("it ran to its end", False, repr(e))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        sys.exit(results.end())
    program = make(args.tree.resolve(), out / "program", args.again)
    lines, results = [], []

    def tell(line):
        print(line, flush=True)
        lines.append(line)

    tell("a compiled program; no card outside but where a scenario says so")
    for scenario in SCENARIOS:
        name = scenario.__name__
        lab, problem = Lab(program, out / name, tell), None
        try:
            scenario(lab, random.Random(args.seed), args.rounds)
        except (Wrong, BrokenPipeError) as e:
            problem = str(e) or type(e).__name__
        code = lab.end()
        problem = problem or (f"the program ended with {code}" if code else None)
        results.append({"scenario": name, "ok": problem is None, "problem": problem, "checks": lab.checks, "frames": lab.frames})
        tell(f"{'ok   ' if problem is None else 'WRONG'} {name}: {lab.frames} frames, {lab.checks} checks" + (f": {problem}" if problem else ""))
    good = all(r["ok"] for r in results)
    tell(f"{'all as it should be' if good else 'WRONG'}: {sum(r['checks'] for r in results)} checks in {len(results)} scenarios")
    (out / "report.txt").write_text("\n".join(lines) + "\n")
    (out / "result.json").write_text(json.dumps({"ok": good, "seed": args.seed, "scenarios": results}, indent=1) + "\n")
    sys.exit(0 if good else 1)


if __name__ == "__main__":
    main()
