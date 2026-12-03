import {test} from 'node:test';
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {peerArgs} from '../lib/runner.ts';

test('effective peer SSH configuration requires the dedicated identity, pin and hybrid exchange',()=>{
  const output=execFileSync('ssh',['-G','-T',...peerArgs('/state','user@192.0.2.1')],{encoding:'utf8'});
  const lines=output.trim().split('\n');
  for(const setting of ['identityfile /state/ssh/id_rsa','userknownhostsfile /state/ssh/known_hosts_rsa',
    'globalknownhostsfile /dev/null','hostkeyalgorithms rsa-sha2-512,rsa-sha2-256',
    'pubkeyacceptedalgorithms rsa-sha2-512,rsa-sha2-256','kexalgorithms sntrup761x25519-sha512@openssh.com',
    'identitiesonly yes','batchmode yes','stricthostkeychecking true']) {
    assert.ok(lines.includes(setting),setting);
  }
});
