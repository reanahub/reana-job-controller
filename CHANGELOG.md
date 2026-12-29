<!-- markdownlint-disable MD013 -->
<!-- markdownlint-disable MD024 -->
<!-- markdownlint-disable MD024 -->

# Changelog

## [0.9.5](https://github.com/reanahub/reana-job-controller/compare/0.9.4...0.9.5) (2026-12-29)


### Build

* **deps:** update reana-auth-vomsproxy to 1.3.1 ([#486](https://github.com/reanahub/reana-job-controller/issues/486)) ([1827c82](https://github.com/reanahub/reana-job-controller/commit/1827c8248793d1c08a9843904fccf04bb4fba30b))
* **deps:** update reana-auth-vomsproxy to 1.3.1 ([#486](https://github.com/reanahub/reana-job-controller/issues/486)) ([dacbfa0](https://github.com/reanahub/reana-job-controller/commit/dacbfa03490d0374701664e77dbaf70a8a00e3fc))
* **docker:** replace alien with rpm2cpio for RPM conversion ([#507](https://github.com/reanahub/reana-job-controller/issues/507)) ([0d418ce](https://github.com/reanahub/reana-job-controller/commit/0d418cecded89ada4c7f414fc3a3b46e0c0369e9))
* **docker:** use UTF-8 even when uWSGI starts directly ([#593](https://github.com/reanahub/reana-job-controller/issues/593)) ([68e0be0](https://github.com/reanahub/reana-job-controller/commit/68e0be0a353dbf0fc2c80873d941646da81f167d)), refs [#588](https://github.com/reanahub/reana-job-controller/issues/588)
* **docker:** use uWSGI server instead of Flask ([#517](https://github.com/reanahub/reana-job-controller/issues/517)) ([a8e49b4](https://github.com/reanahub/reana-job-controller/commit/a8e49b4c22b8eb57fb221b308ac32459697e4302))
* **htcondorcern:** source CERN security config from RPMs ([#354](https://github.com/reanahub/reana-job-controller/issues/354)) ([af55efb](https://github.com/reanahub/reana-job-controller/commit/af55efb651c7e38426c8e3aff710c61339a38f88))
* **python:** declare licence without deprecated classifier ([#570](https://github.com/reanahub/reana-job-controller/issues/570)) ([cdc1c3a](https://github.com/reanahub/reana-job-controller/commit/cdc1c3ae07e35952e40e78f239de75a97113435d))
* **python:** pin paramiko below 5 to keep GSSAPI ([#528](https://github.com/reanahub/reana-job-controller/issues/528)) ([a13bf31](https://github.com/reanahub/reana-job-controller/commit/a13bf319c8b541e5ef7d35c696a7f098bd76db97))
* **python:** pin setuptools below 81 ([#500](https://github.com/reanahub/reana-job-controller/issues/500)) ([b9c76c4](https://github.com/reanahub/reana-job-controller/commit/b9c76c4b7ffbb6f98ed5828468bb6ba465b29b7d))
* **python:** require Python 3.12 or later ([#601](https://github.com/reanahub/reana-job-controller/issues/601)) ([3508327](https://github.com/reanahub/reana-job-controller/commit/35083272c1e59c02efafe31011c86b7dbf891ff9))
* **python:** upgrade to Flask 3.x ([#514](https://github.com/reanahub/reana-job-controller/issues/514)) ([4258c39](https://github.com/reanahub/reana-job-controller/commit/4258c395c24b73abe7dc73a7a9259b7d811f9218))


### Features

* **compute4punch:** verify the host key of the login node ([#567](https://github.com/reanahub/reana-job-controller/issues/567)) ([0b1fa12](https://github.com/reanahub/reana-job-controller/commit/0b1fa12dc634ee391660d3ed142456a11242f4a6))
* **config:** allow customising minimum Kubernetes job user ID ([#518](https://github.com/reanahub/reana-job-controller/issues/518)) ([029d405](https://github.com/reanahub/reana-job-controller/commit/029d405cad000465a6d3a858f73afa12ad411358))
* **docker:** support HTCondor submission on ARM64 ([#530](https://github.com/reanahub/reana-job-controller/issues/530)) ([50ebd2a](https://github.com/reanahub/reana-job-controller/commit/50ebd2a162f081d7e16243b4ab58ab065d7125b3))
* **htcondorcern:** add CPU/memory/disk/requirements hints ([#521](https://github.com/reanahub/reana-job-controller/issues/521)) ([88bc106](https://github.com/reanahub/reana-job-controller/commit/88bc106c878bcc95da5c09b17e5c8a72f2863607))
* **job-manager:** add `user-uuid` label to runtime job pods ([#496](https://github.com/reanahub/reana-job-controller/issues/496)) ([a3479a1](https://github.com/reanahub/reana-job-controller/commit/a3479a1ab5a2747595aacc6ed86e6831a0c286c8))
* **job-manager:** add Kueue scheduling option for user workloads ([#492](https://github.com/reanahub/reana-job-controller/issues/492)) ([f014442](https://github.com/reanahub/reana-job-controller/commit/f0144421bdd280f4c0a4f919b3af98b17d66e4c5))
* **job-manager:** add read-only root filesystem option for jobs ([#545](https://github.com/reanahub/reana-job-controller/issues/545)) ([17c850e](https://github.com/reanahub/reana-job-controller/commit/17c850efc0779c819d8865fc8005be2810c20025))
* **job-manager:** label user jobs with reana.io labels ([#600](https://github.com/reanahub/reana-job-controller/issues/600)) ([b78edbf](https://github.com/reanahub/reana-job-controller/commit/b78edbf73f6a0392fa812357a5297f54fdf5f06d))
* **kubernetes:** add resource settings in Kubernetes jobs ([#484](https://github.com/reanahub/reana-job-controller/issues/484)) ([1827c82](https://github.com/reanahub/reana-job-controller/commit/1827c8248793d1c08a9843904fccf04bb4fba30b))
* **kubernetes:** add resource settings in Kubernetes jobs ([#484](https://github.com/reanahub/reana-job-controller/issues/484)) ([4753ce2](https://github.com/reanahub/reana-job-controller/commit/4753ce227efa2bd5b48046d0e650569a0c91abf4))
* **kubernetes:** set explicit runAsNonRoot on job pods ([#519](https://github.com/reanahub/reana-job-controller/issues/519)) ([bd91b2b](https://github.com/reanahub/reana-job-controller/commit/bd91b2b5823104599c93636a7f7ddb02fc39ad19))
* **rest:** reject unvetted images at job submission ([#523](https://github.com/reanahub/reana-job-controller/issues/523)) ([ec85ea4](https://github.com/reanahub/reana-job-controller/commit/ec85ea4b475277dde5b19bee96d8697fa43ef535))
* **rest:** relay status events of the current workflow ([#568](https://github.com/reanahub/reana-job-controller/issues/568)) ([cc00d66](https://github.com/reanahub/reana-job-controller/commit/cc00d66dc674090641d01ae4599daac055cace63))
* **runtime:** bootstrap job-controller as non-root ([#527](https://github.com/reanahub/reana-job-controller/issues/527)) ([8fd6e80](https://github.com/reanahub/reana-job-controller/commit/8fd6e808b72da289264abb273c1e6073a3089449))
* **slurmcern:** add option not to delegate Kerberos credentials ([#567](https://github.com/reanahub/reana-job-controller/issues/567)) ([af0102d](https://github.com/reanahub/reana-job-controller/commit/af0102d8db4733fcd6f65244d96ea27d11f29f32))
* **slurmcern:** cache SIF images across workflows ([#528](https://github.com/reanahub/reana-job-controller/issues/528)) ([6b7cacf](https://github.com/reanahub/reana-job-controller/commit/6b7cacfbf6e564aa2f333216e35afac31709901e))
* **slurmcern:** verify the host key of the Slurm head node ([#557](https://github.com/reanahub/reana-job-controller/issues/557)) ([bdc580c](https://github.com/reanahub/reana-job-controller/commit/bdc580c75b95b6aaffb899cf7b05dc59eb74cfba)), refs [#556](https://github.com/reanahub/reana-job-controller/issues/556)


### Bug fixes

* **compute4punch:** keep file transfers within the workspace ([#567](https://github.com/reanahub/reana-job-controller/issues/567)) ([2cc164a](https://github.com/reanahub/reana-job-controller/commit/2cc164a6787b18648606acc46de02b3c1a1c0d88))
* **compute4punch:** pass the user token through standard input ([#567](https://github.com/reanahub/reana-job-controller/issues/567)) ([0047a8a](https://github.com/reanahub/reana-job-controller/commit/0047a8a887315911545e6676d021736dbce1c3ee))
* **config:** update reana-auth-vomsproxy to 1.3.1 to fix WLCG IAM ([#481](https://github.com/reanahub/reana-job-controller/issues/481)) ([48c362f](https://github.com/reanahub/reana-job-controller/commit/48c362fc975d9ee0e18af2f4fcd5ede6ed923134))
* **config:** use glob for egg-info in flake8 exclude ([#516](https://github.com/reanahub/reana-job-controller/issues/516)) ([fcd7a71](https://github.com/reanahub/reana-job-controller/commit/fcd7a71fec16b095daa3667e93a2b1b79f8e934e))
* **config:** use KUEUE_ENABLED consistently ([#510](https://github.com/reanahub/reana-job-controller/issues/510)) ([336b52e](https://github.com/reanahub/reana-job-controller/commit/336b52e8550fce41179e1cfb86d62d0db73912b9))
* **git:** update .gitignore to exclude modules directory ([#520](https://github.com/reanahub/reana-job-controller/issues/520)) ([627c09e](https://github.com/reanahub/reana-job-controller/commit/627c09ed2bb0c8ac08721a0f41118e316ad60407))
* **htcondorcern:** detect returned Kerberos caches ([#354](https://github.com/reanahub/reana-job-controller/issues/354)) ([b2e0947](https://github.com/reanahub/reana-job-controller/commit/b2e0947d11090b0d39b427f769bf413c60603965))
* **htcondorcern:** enable ngauth reverse DNS fallback ([#354](https://github.com/reanahub/reana-job-controller/issues/354)) ([5420827](https://github.com/reanahub/reana-job-controller/commit/54208275284fd64d996ce1ad3d3c092281586b5f))
* **htcondorcern:** forward Kerberos credentials to jobs ([#354](https://github.com/reanahub/reana-job-controller/issues/354)) ([aee11af](https://github.com/reanahub/reana-job-controller/commit/aee11af3bda5b63141440b83f1879eb12e720fb0))
* **htcondorcern:** harden staged output handling ([#530](https://github.com/reanahub/reana-job-controller/issues/530)) ([e7eb531](https://github.com/reanahub/reana-job-controller/commit/e7eb531bba194f3bbdd1f32976728c42570c2713))
* **htcondorcern:** keep job inputs within the workspace ([#565](https://github.com/reanahub/reana-job-controller/issues/565)) ([d18975f](https://github.com/reanahub/reana-job-controller/commit/d18975fcdbac40986e328d643a76c136d34bc127))
* **htcondorcern:** keep step names and other values literal ([#559](https://github.com/reanahub/reana-job-controller/issues/559)) ([19e259e](https://github.com/reanahub/reana-job-controller/commit/19e259e9c11feef199187d665ade1c0c5d988840))
* **htcondorcern:** let jobs use Snakemake storage files ([#592](https://github.com/reanahub/reana-job-controller/issues/592)) ([f038efb](https://github.com/reanahub/reana-job-controller/commit/f038efb77ecc71f9fbcbeecc7081db4a68458e14))
* **htcondorcern:** mark removed and lost jobs as failed ([#579](https://github.com/reanahub/reana-job-controller/issues/579)) ([08baebb](https://github.com/reanahub/reana-job-controller/commit/08baebb200038be6e2bfc66cd2b896f13b26d1cb)), refs [#562](https://github.com/reanahub/reana-job-controller/issues/562)
* **htcondorcern:** preserve workspace through Docker entrypoints ([#532](https://github.com/reanahub/reana-job-controller/issues/532)) ([4e28813](https://github.com/reanahub/reana-job-controller/commit/4e288136ca9a1c9dcef852e7abe3a0190ebdef32)), refs [#531](https://github.com/reanahub/reana-job-controller/issues/531)
* **htcondorcern:** read workspace files without following links ([#566](https://github.com/reanahub/reana-job-controller/issues/566)) ([046e5c5](https://github.com/reanahub/reana-job-controller/commit/046e5c5036b1ee5277d7e199d5001feedb644155))
* **htcondorcern:** return only new and modified files from jobs ([#589](https://github.com/reanahub/reana-job-controller/issues/589)) ([de6a4a9](https://github.com/reanahub/reana-job-controller/commit/de6a4a9d601a05c05495b5b0ab0eaa4648d9d8b0)), refs [#560](https://github.com/reanahub/reana-job-controller/issues/560)
* **htcondorcern:** run Yadage commands without workspace paths ([#594](https://github.com/reanahub/reana-job-controller/issues/594)) ([71d8bcb](https://github.com/reanahub/reana-job-controller/commit/71d8bcbd7a4d14662c6cd3356a8c09e346611b2a))
* **htcondorcern:** set REANA_WORKSPACE to the job's directory ([#594](https://github.com/reanahub/reana-job-controller/issues/594)) ([d2ca10d](https://github.com/reanahub/reana-job-controller/commit/d2ca10db49435c081ecaaf9dfc7ef8e503c4da2a)), refs [#321](https://github.com/reanahub/reana-job-controller/issues/321)
* **htcondorcern:** stage returned job outputs ([#530](https://github.com/reanahub/reana-job-controller/issues/530)) ([7ad17b8](https://github.com/reanahub/reana-job-controller/commit/7ad17b8d114b56d5be97a56618970f2091439033))
* **htcondorcern:** stop querying all jobs when none are left ([#583](https://github.com/reanahub/reana-job-controller/issues/583)) ([54d17f4](https://github.com/reanahub/reana-job-controller/commit/54d17f4695e3542b8eacdd159c602d54d40992e3)), refs [#580](https://github.com/reanahub/reana-job-controller/issues/580)
* **htcondorcern:** validate and remove Docker Kerberos caches ([#537](https://github.com/reanahub/reana-job-controller/issues/537)) ([5411990](https://github.com/reanahub/reana-job-controller/commit/541199089dce2c40bcd1aacb13f3405ffe94c14e)), refs [#535](https://github.com/reanahub/reana-job-controller/issues/535)
* **job-db:** recover from lost database connections ([#576](https://github.com/reanahub/reana-job-controller/issues/576)) ([570ccba](https://github.com/reanahub/reana-job-controller/commit/570ccba12fe631cdba33b88e84bc902fe3540301)), refs [#573](https://github.com/reanahub/reana-job-controller/issues/573)
* **job-db:** release logs of finished jobs from memory ([#575](https://github.com/reanahub/reana-job-controller/issues/575)) ([fb2cbac](https://github.com/reanahub/reana-job-controller/commit/fb2cbac4d74f1c610f83950dbea9233082c79ba6)), refs [#563](https://github.com/reanahub/reana-job-controller/issues/563)
* **job-manager:** default job env_vars to empty dictionary ([#528](https://github.com/reanahub/reana-job-controller/issues/528)) ([4ce5025](https://github.com/reanahub/reana-job-controller/commit/4ce5025c8338fa3d52fbada9c11f36c5b17fa4dc))
* **job-monitor:** allow adding jobs while reading the job list ([#577](https://github.com/reanahub/reana-job-controller/issues/577)) ([cc11d27](https://github.com/reanahub/reana-job-controller/commit/cc11d27d2dd86695c13df0ca97c704e7c6c9bc3a)), refs [#574](https://github.com/reanahub/reana-job-controller/issues/574)
* **kubernetes:** apply the workspace umask to job commands ([#548](https://github.com/reanahub/reana-job-controller/issues/548)) ([41ccdfc](https://github.com/reanahub/reana-job-controller/commit/41ccdfc0e2f4393268cc37a6330be0a67c699a30)), refs [#546](https://github.com/reanahub/reana-job-controller/issues/546)
* **kubernetes:** bypass kubernetes 36 pod log deserialiser ([#522](https://github.com/reanahub/reana-job-controller/issues/522)) ([11a222e](https://github.com/reanahub/reana-job-controller/commit/11a222e153f4b4c8987c83a34ef837235bab02b8))
* **nss_wrapper:** use fixed library path and validate names ([#547](https://github.com/reanahub/reana-job-controller/issues/547)) ([f32a1ae](https://github.com/reanahub/reana-job-controller/commit/f32a1ae173d45008c34e7cf57c5456e1914fb70b))
* **rest:** verify jobs of the current workflow ([#564](https://github.com/reanahub/reana-job-controller/issues/564)) ([bf50ccd](https://github.com/reanahub/reana-job-controller/commit/bf50ccd9152cbbda92a402d282a5e8b737fcde68))
* **runtime:** serve the debug job controller on localhost only ([#558](https://github.com/reanahub/reana-job-controller/issues/558)) ([861bdb0](https://github.com/reanahub/reana-job-controller/commit/861bdb02fc143f8350173717eb7d12206789e4b6))
* **slurmcern:** accept jobs with spaces in their names ([#591](https://github.com/reanahub/reana-job-controller/issues/591)) ([7c90ad1](https://github.com/reanahub/reana-job-controller/commit/7c90ad1702fb3595b2774bf208952ee7d9b6da08))
* **slurmcern:** cancel running jobs when stopping a workflow ([#586](https://github.com/reanahub/reana-job-controller/issues/586)) ([3a04fc9](https://github.com/reanahub/reana-job-controller/commit/3a04fc9829960b133e7cb1137a5f10f70b115bbc)), refs [#237](https://github.com/reanahub/reana-job-controller/issues/237)
* **slurmcern:** finish parallel Snakemake workflows successfully ([#591](https://github.com/reanahub/reana-job-controller/issues/591)) ([b8c68e0](https://github.com/reanahub/reana-job-controller/commit/b8c68e0258887972a6e367520b36de637d374834))
* **slurmcern:** keep file transfers within the workspace ([#566](https://github.com/reanahub/reana-job-controller/issues/566)) ([8b431b3](https://github.com/reanahub/reana-job-controller/commit/8b431b3edab6909a9cf4b4e3475b1d5acd918905))
* **slurmcern:** keep files of running jobs intact ([#591](https://github.com/reanahub/reana-job-controller/issues/591)) ([f004bfe](https://github.com/reanahub/reana-job-controller/commit/f004bfec69f4b57ea18d2c6b542213665a080e77))
* **slurmcern:** keep outputs that Snakemake touches intact ([#597](https://github.com/reanahub/reana-job-controller/issues/597)) ([c78a715](https://github.com/reanahub/reana-job-controller/commit/c78a71585a6019905b869938f57b8bb6ac74c362)), refs [#596](https://github.com/reanahub/reana-job-controller/issues/596)
* **slurmcern:** pass REANA_WORKSPACE and other variables to jobs ([#594](https://github.com/reanahub/reana-job-controller/issues/594)) ([f548855](https://github.com/reanahub/reana-job-controller/commit/f5488552757192420e14c2d99c3d3f3f0b71b99f)), refs [#321](https://github.com/reanahub/reana-job-controller/issues/321)
* **slurmcern:** preserve Kerberos host for GSSAPI ([#528](https://github.com/reanahub/reana-job-controller/issues/528)) ([393bc66](https://github.com/reanahub/reana-job-controller/commit/393bc66666221d8c909a23f582e1f16f84fc6e88))
* **slurmcern:** recover status of jobs no longer known to Slurm ([#585](https://github.com/reanahub/reana-job-controller/issues/585)) ([ba909a6](https://github.com/reanahub/reana-job-controller/commit/ba909a6af75d32290e81306f93a570a82058d561)), refs [#581](https://github.com/reanahub/reana-job-controller/issues/581)
* **slurmcern:** replace uploaded files at once ([#597](https://github.com/reanahub/reana-job-controller/issues/597)) ([6d7600d](https://github.com/reanahub/reana-job-controller/commit/6d7600da2894c56eeffb2028c62c4b383753a9b5)), refs [#596](https://github.com/reanahub/reana-job-controller/issues/596)
* **slurmcern:** reuse pulled container images ([#528](https://github.com/reanahub/reana-job-controller/issues/528)) ([7f0855d](https://github.com/reanahub/reana-job-controller/commit/7f0855d097020dff5a64033d6b880594d667eef1))
* **slurmcern:** run the right command in parallel jobs ([#591](https://github.com/reanahub/reana-job-controller/issues/591)) ([ad7813d](https://github.com/reanahub/reana-job-controller/commit/ad7813d27b76c127703ac3582364678d8ff16538))
* **slurmcern:** update default partition to photon ([#528](https://github.com/reanahub/reana-job-controller/issues/528)) ([8fdde05](https://github.com/reanahub/reana-job-controller/commit/8fdde05067e13a197f09e23c8657cdad016d8c8d))
* **slurmcern:** use the run time requested by users ([#584](https://github.com/reanahub/reana-job-controller/issues/584)) ([98b4e30](https://github.com/reanahub/reana-job-controller/commit/98b4e307981fce30f0e281155eed00ad562e4a81)), refs [#552](https://github.com/reanahub/reana-job-controller/issues/552)
* **slurmcern:** wait between checks of running jobs ([#582](https://github.com/reanahub/reana-job-controller/issues/582)) ([02c5d10](https://github.com/reanahub/reana-job-controller/commit/02c5d10d9de6b554b30e71787c6e39224f8da75d)), refs [#578](https://github.com/reanahub/reana-job-controller/issues/578)
* **ssh:** use separate connections for Slurm and Compute4PUNCH ([#567](https://github.com/reanahub/reana-job-controller/issues/567)) ([d427fcd](https://github.com/reanahub/reana-job-controller/commit/d427fcd76b26488792b0a323b6516ee55129b603))
* **utils:** keep workflow logs appended concurrently ([#602](https://github.com/reanahub/reana-job-controller/issues/602)) ([1c2db60](https://github.com/reanahub/reana-job-controller/commit/1c2db60a9d9b1b5decc821a99c2333bce469d43d))
* **utils:** start kinit without a shell ([#547](https://github.com/reanahub/reana-job-controller/issues/547)) ([9319683](https://github.com/reanahub/reana-job-controller/commit/931968398dd2f0381866389e7f7a993bdd9e9300))


### Code refactoring

* **htcondorcern:** migrate Python bindings to htcondor2 ([#530](https://github.com/reanahub/reana-job-controller/issues/530)) ([dbfe697](https://github.com/reanahub/reana-job-controller/commit/dbfe697dd090fd789ae0e8c3f1c24d8a98aad2ad))
* **pytest:** drop pytest-reana for reana-commons[tests] ([#515](https://github.com/reanahub/reana-job-controller/issues/515)) ([680d1d2](https://github.com/reanahub/reana-job-controller/commit/680d1d2a4d933d3c0577c9d5c8d63191a882b54d))


### Code style

* **docker:** clean Kerberos patch whitespace ([#530](https://github.com/reanahub/reana-job-controller/issues/530)) ([cf09d33](https://github.com/reanahub/reana-job-controller/commit/cf09d3315dd28e1129c0253fe8595d7525adcfc6))
* **python:** adapt code base to the new black version ([#500](https://github.com/reanahub/reana-job-controller/issues/500)) ([4a3033e](https://github.com/reanahub/reana-job-controller/commit/4a3033e89ca7512558686788520fece93b6d3d9a))


### Test suite

* **kubernetes:** expect default UID as integer ([#528](https://github.com/reanahub/reana-job-controller/issues/528)) ([250912a](https://github.com/reanahub/reana-job-controller/commit/250912a1a2b681ab388c4fed5a4910d7480e172e))


### Continuous integration

* **actions:** upgrade GitHub actions to latest versions ([#572](https://github.com/reanahub/reana-job-controller/issues/572)) ([a78588c](https://github.com/reanahub/reana-job-controller/commit/a78588cb6a59ff1cdf294fd61c7594f9691ec3d5))
* **commitlint:** fix local running of commit linter on macOS ([#487](https://github.com/reanahub/reana-job-controller/issues/487)) ([7cd4707](https://github.com/reanahub/reana-job-controller/commit/7cd4707b5fac76cb671a67d7af102cd1db543442))
* **docker:** remove unused image release job ([#571](https://github.com/reanahub/reana-job-controller/issues/571)) ([e90d58f](https://github.com/reanahub/reana-job-controller/commit/e90d58f44a2b197ac7e202586bad3201d76ce898))
* **docker:** run containerised tests as root on Darwin ([#528](https://github.com/reanahub/reana-job-controller/issues/528)) ([e0f4501](https://github.com/reanahub/reana-job-controller/commit/e0f45011fc346c3eb4959c722d06e4c98332fa6f))
* **docker:** skip false positive secret check ([#528](https://github.com/reanahub/reana-job-controller/issues/528)) ([e794e25](https://github.com/reanahub/reana-job-controller/commit/e794e25ee1b081d12630d7ed1a2bb6ad30152734))
* **jsonlint:** add JSON linting ([#491](https://github.com/reanahub/reana-job-controller/issues/491)) ([872a983](https://github.com/reanahub/reana-job-controller/commit/872a9838336ed273cc4835d865e24d270e7936f2))
* **markdownlint:** add Markdown linting ([#491](https://github.com/reanahub/reana-job-controller/issues/491)) ([3809916](https://github.com/reanahub/reana-job-controller/commit/380991695984d80ff1762f706ce18037a2c202f3))
* **markdownlint:** less permissive global configuration ([#503](https://github.com/reanahub/reana-job-controller/issues/503)) ([fda1b31](https://github.com/reanahub/reana-job-controller/commit/fda1b31d7da7157e7b93c2f9620f32c046974401))
* **prettier:** add Prettier code formatting checks ([#491](https://github.com/reanahub/reana-job-controller/issues/491)) ([128ca8d](https://github.com/reanahub/reana-job-controller/commit/128ca8d5ddf2347aeb8f98929a6d380a3ef47b27))
* **pytest:** move to PostgreSQL 18.6 ([#543](https://github.com/reanahub/reana-job-controller/issues/543)) ([ec4693f](https://github.com/reanahub/reana-job-controller/commit/ec4693fec38e4e7f2873540641c12f2054b2ef58))
* **release-please:** upgrade action to v5 ([#533](https://github.com/reanahub/reana-job-controller/issues/533)) ([cda9b5d](https://github.com/reanahub/reana-job-controller/commit/cda9b5deb228b02688e99491ea80378c9dbdddcb))
* **run-tests:** add usage help and refactor options ([#503](https://github.com/reanahub/reana-job-controller/issues/503)) ([565e808](https://github.com/reanahub/reana-job-controller/commit/565e808c1be8a86517b88fecf2428f3cda799a32))
* **run-tests:** fix macOS test workflow ([#515](https://github.com/reanahub/reana-job-controller/issues/515)) ([8afc0cb](https://github.com/reanahub/reana-job-controller/commit/8afc0cbd551a9b51d88457291d632b5ca51854f9))
* **run-tests:** improve old DB container cleanup ([#514](https://github.com/reanahub/reana-job-controller/issues/514)) ([7d5657a](https://github.com/reanahub/reana-job-controller/commit/7d5657aef4abfc3d97062927469f238b9a6a95b7))
* **run-tests:** use clear headings and highlight errors ([#598](https://github.com/reanahub/reana-job-controller/issues/598)) ([3b720c0](https://github.com/reanahub/reana-job-controller/commit/3b720c0fcb7ba1e71e521814dcbdb60517e9f9aa))
* **runners:** upgrade CI runners to Ubuntu 22.04 ([#486](https://github.com/reanahub/reana-job-controller/issues/486)) ([1827c82](https://github.com/reanahub/reana-job-controller/commit/1827c8248793d1c08a9843904fccf04bb4fba30b))
* **runners:** upgrade CI runners to Ubuntu 22.04 ([#486](https://github.com/reanahub/reana-job-controller/issues/486)) ([bfbbd7c](https://github.com/reanahub/reana-job-controller/commit/bfbbd7c63e12ca3f56cc13fd356c3db389af7bf7))
* **shfmt:** add shell script formatting checks ([#491](https://github.com/reanahub/reana-job-controller/issues/491)) ([65a7389](https://github.com/reanahub/reana-job-controller/commit/65a7389336e0865c8a827ce95aeedeec1c505b86))
* **yamllint:** add YAML linting ([#489](https://github.com/reanahub/reana-job-controller/issues/489)) ([112afe5](https://github.com/reanahub/reana-job-controller/commit/112afe5812b0d6b570ef5bfda532769fb4863f6d)), refs [#488](https://github.com/reanahub/reana-job-controller/issues/488)

## [Unreleased](https://github.com/reanahub/reana-job-controller/compare/0.9.4...HEAD)

### Documentation

* **kubernetes:** note that user job containers now run with `capabilities.drop: [ALL]` and `seccompProfile: RuntimeDefault` when `K8S_USE_SECURITY_CONTEXT` is enabled, which may require adjustments for workflow images that depend on extra Linux capabilities or unconfined syscalls

## [0.9.4](https://github.com/reanahub/reana-job-controller/compare/0.9.3...0.9.4) (2024-11-29)

### Build

* **deps:** update reana-auth-vomsproxy to 1.3.0 ([#466](https://github.com/reanahub/reana-job-controller/issues/466)) ([72e9ea1](https://github.com/reanahub/reana-job-controller/commit/72e9ea1442d2b6cf7d466d0701e269fda1e15b22))
* **docker:** pin setuptools 70 ([#465](https://github.com/reanahub/reana-job-controller/issues/465)) ([c593d9b](https://github.com/reanahub/reana-job-controller/commit/c593d9bc84763f142573396be48c762eefa8f6ec))
* **python:** bump shared REANA packages as of 2024-11-28 ([#477](https://github.com/reanahub/reana-job-controller/issues/477)) ([9cdd06c](https://github.com/reanahub/reana-job-controller/commit/9cdd06c72faa5ded628b2766113ab37ac06f5868))

### Features

* **backends:** add new Compute4PUNCH backend ([#430](https://github.com/reanahub/reana-job-controller/issues/430)) ([4243252](https://github.com/reanahub/reana-job-controller/commit/42432522c8d9dd5e4ee908a16b1be87046908e08))

### Bug fixes

* **config:** read secret key from env ([#476](https://github.com/reanahub/reana-job-controller/issues/476)) ([1b5aa98](https://github.com/reanahub/reana-job-controller/commit/1b5aa98b0ed76ea614dac1209ba23b366d417d9f))
* **config:** update reana-auth-vomsproxy to 1.2.1 to fix WLCG IAM ([#457](https://github.com/reanahub/reana-job-controller/issues/457)) ([132868f](https://github.com/reanahub/reana-job-controller/commit/132868f4824a0f4049febf17c90bea0df838e724))
* **htcondorcern:** run provided command in unpacked image ([#474](https://github.com/reanahub/reana-job-controller/issues/474)) ([9cda591](https://github.com/reanahub/reana-job-controller/commit/9cda591affaa1f821409961ec4e379e1bf5fa248)), closes [#471](https://github.com/reanahub/reana-job-controller/issues/471)
* **htcondorcern:** support multiline commands ([#474](https://github.com/reanahub/reana-job-controller/issues/474)) ([eb07aa9](https://github.com/reanahub/reana-job-controller/commit/eb07aa9b7b03d38dd47cd004ff8b48440ad45c2a)), closes [#470](https://github.com/reanahub/reana-job-controller/issues/470)
* **kubernetes:** avoid privilege escalation in Kubernetes jobs ([#476](https://github.com/reanahub/reana-job-controller/issues/476)) ([389f0ea](https://github.com/reanahub/reana-job-controller/commit/389f0ea9606d4ac5fa24458b7cef39e8ab430c64))

## [0.9.3](https://github.com/reanahub/reana-job-controller/compare/0.9.2...0.9.3) (2024-03-04)

### Build

* **certificates:** update expired CERN Grid CA certificate ([#440](https://github.com/reanahub/reana-job-controller/issues/440)) ([8d6539a](https://github.com/reanahub/reana-job-controller/commit/8d6539a94af035aca1191c9a6a7ff43791a3c930)), closes [#439](https://github.com/reanahub/reana-job-controller/issues/439)
* **docker:** non-editable submodules in "latest" mode ([#416](https://github.com/reanahub/reana-job-controller/issues/416)) ([3bdda63](https://github.com/reanahub/reana-job-controller/commit/3bdda6367d9a4682028a2a7df7268e4c9b42ef6c))
* **python:** bump all required packages as of 2024-03-04 ([#442](https://github.com/reanahub/reana-job-controller/issues/442)) ([de119eb](https://github.com/reanahub/reana-job-controller/commit/de119eb8f663dcfe1a126747a7c404e39ece47c0))
* **python:** bump shared REANA packages as of 2024-03-04 ([#442](https://github.com/reanahub/reana-job-controller/issues/442)) ([fc77628](https://github.com/reanahub/reana-job-controller/commit/fc776284abe15030581d5adf4aa575f4f3a1c756))

### Features

* **shutdown:** stop all running jobs before stopping workflow ([#423](https://github.com/reanahub/reana-job-controller/issues/423)) ([866675b](https://github.com/reanahub/reana-job-controller/commit/866675b7288e840130cfee851f4a248a9ae2617d))

### Bug fixes

* **database:** limit the number of open database connections ([#437](https://github.com/reanahub/reana-job-controller/issues/437)) ([980f749](https://github.com/reanahub/reana-job-controller/commit/980f74982b75176c5958f09bc581e941cdf44310))

### Performance improvements

* **cache:** avoid caching jobs when the cache is disabled ([#435](https://github.com/reanahub/reana-job-controller/issues/435)) ([553468f](https://github.com/reanahub/reana-job-controller/commit/553468f55f6b63cebba45ccd460593131e5dcfea)), closes [#422](https://github.com/reanahub/reana-job-controller/issues/422)

### Code refactoring

* **db:** set job status also in the main database ([#423](https://github.com/reanahub/reana-job-controller/issues/423)) ([9d6fc99](https://github.com/reanahub/reana-job-controller/commit/9d6fc99063deb468fe9d45d9ad626c745c7bd827))
* **docs:** move from reST to Markdown ([#428](https://github.com/reanahub/reana-job-controller/issues/428)) ([4732884](https://github.com/reanahub/reana-job-controller/commit/4732884a3da52694fb86d72873eceef3ad2deb27))
* **monitor:** centralise logs and status updates ([#423](https://github.com/reanahub/reana-job-controller/issues/423)) ([3685b01](https://github.com/reanahub/reana-job-controller/commit/3685b01a57e1d0b1bd363534ff331b988e04719e))
* **monitor:** move fetching of logs to job-manager ([#423](https://github.com/reanahub/reana-job-controller/issues/423)) ([1fc117e](https://github.com/reanahub/reana-job-controller/commit/1fc117ebb3dd908a01ee3fd539fa24a07cdb4d16))

### Code style

* **black:** format with black v24 ([#426](https://github.com/reanahub/reana-job-controller/issues/426)) ([8a2757e](https://github.com/reanahub/reana-job-controller/commit/8a2757ee8bf52d1d5189f1dd1d690cb8922599cb))

### Continuous integration

* **commitlint:** addition of commit message linter ([#417](https://github.com/reanahub/reana-job-controller/issues/417)) ([f547d3b](https://github.com/reanahub/reana-job-controller/commit/f547d3bc25f438203252ea149cf6c6e5d2428189))
* **commitlint:** allow release commit style ([#443](https://github.com/reanahub/reana-job-controller/issues/443)) ([0fc9794](https://github.com/reanahub/reana-job-controller/commit/0fc9794bfbe2799bb9666ec5b2ff1dd15def8c34))
* **commitlint:** check for the presence of concrete PR number ([#425](https://github.com/reanahub/reana-job-controller/issues/425)) ([35bc1c5](https://github.com/reanahub/reana-job-controller/commit/35bc1c5acb1aa8ff51689142a007da66e49d8d2b))
* **pytest:** move to PostgreSQL 14.10 ([#429](https://github.com/reanahub/reana-job-controller/issues/429)) ([42622fa](https://github.com/reanahub/reana-job-controller/commit/42622fa1597e49fae36c625941188be5a093eda9))
* **release-please:** initial configuration ([#417](https://github.com/reanahub/reana-job-controller/issues/417)) ([fca6f74](https://github.com/reanahub/reana-job-controller/commit/fca6f74aa0d0e55e41d96b0e79c66a5cb3517189))
* **release-please:** update version in Dockerfile/OpenAPI specs ([#421](https://github.com/reanahub/reana-job-controller/issues/421)) ([e6742f2](https://github.com/reanahub/reana-job-controller/commit/e6742f2911df46dfbef3b7e9104330d58e2b4211))
* **shellcheck:** fix exit code propagation ([#425](https://github.com/reanahub/reana-job-controller/issues/425)) ([8e74a85](https://github.com/reanahub/reana-job-controller/commit/8e74a85c90df00c8734a6cdd81597f583d11d566))

### Documentation

* **authors:** complete list of contributors ([#434](https://github.com/reanahub/reana-job-controller/issues/434)) ([b9f8364](https://github.com/reanahub/reana-job-controller/commit/b9f83647fa8fc337140da5c3f2814ea24a15c5d5))

## 0.9.2 (2023-12-12)

* Adds metadata labels to Dockerfile.
* Adds automated multi-platform container image building for amd64 and arm64 architectures.
* Changes CVMFS support to allow users to automatically mount any available repository.
* Fixes container image building on the arm64 architecture.
* Fixes the creation of Kubernetes jobs by retrying in case of error and by correctly handling the error after reaching the retry limit.
* Fixes job monitoring in cases when job creation fails, for example when it is not possible to successfully mount volumes.

## 0.9.1 (2023-09-27)

* Adds unique error messages to Kubernetes job monitor to more easily identify source of problems.
* Changes Paramiko to version 3.0.0.
* Changes HTCondor to version 9.0.17 (LTS).
* Changes Rucio authentication helper to version 1.1.1 allowing users to override the Rucio server and authentication hosts independently of VO name.
* Fixes intermittent Slurm connection issues by DNS-resolving the Slurm head node IPv4 address before establishing connections.
* Fixes deletion of failed jobs not being performed when Kerberos is enabled.
* Fixes job monitoring to consider OOM-killed jobs as failed.
* Fixes Slurm command generation issues when using fully-qualified image names.
* Fixes location of HTCondor build dependencies.
* Fixes detection of default Rucio server and authentication host for ATLAS VO.
* Fixes container image names to be Podman-compatible.

## 0.9.0 (2023-01-20)

* Adds support for Rucio authentication for workflow jobs.
* Adds support for specifying `slurm_partition` and `slurm_time` for Slurm compute backend jobs.
* Adds Kerberos sidecar container to renew ticket periodically for long-running jobs.
* Changes `reana-auth-vomsproxy` sidecar to the latest stable version to support client-side proxy file generation technique and ESCAPE VOMS.
* Changes default Slurm partition to `inf-short`.
* Changes to PostgreSQL 12.13.
* Changes the base image of the component to Ubuntu 20.04 LTS and reduces final Docker image size by removing build-time dependencies.

## 0.8.1 (2022-02-07)

* Adds support for specifying `kubernetes_job_timeout` for Kubernetes compute backend jobs.
* Adds a new condition to allow processing jobs in case of receiving multiple failed events when job containers are not in a running state.

## 0.8.0 (2021-11-22)

* Adds database connection closure after each REST API request.
* Adds labels to job and run-batch pods to reduce k8s events to listen to for `job-monitor`.
* Fixes auto-mounting of Kubernetes API token inside user jobs by disabling it.
* Changes job dispatching to use only job-specific node labels.
* Changes to PostgreSQL 12.8.

## 0.7.5 (2021-07-05)

* Changes HTCondor to 8.9.11.
* Changes myschedd package and configuration to latest versions.
* Fixes job command formatting bug for CWL workflows on HTCondor.

## 0.7.4 (2021-04-28)

* Adds configuration environment variable to set job memory limits for the Kubernetes compute backend (`REANA_KUBERNETES_JOBS_MEMORY_LIMIT`).
* Fixes Kubernetes job log capture to include information about failures caused by external factors such as OOMKilled.
* Adds support for specifying `kubernetes_memory_limit` for Kubernetes compute backend jobs.

## 0.7.3 (2021-03-17)

* Adds new configuration to toggle Kubernetes user jobs clean up.
* Fixes HTCondor Docker networking and machine version requirement setup.
* Fixes HTCondor logs and workspace files retrieval on job failure.
* Fixes Slurm job submission providing the correct shell environment to run Singularity.
* Changes HTCondor myschedd to the latest version.
* Changes job status `succeeded` to `finished` to use central REANA nomenclature.
* Changes how to deserialise job commands using central REANA-Commons deserialiser function.

## 0.7.2 (2021-02-03)

* Fixes minor code warnings.
* Changes CI system to include Python flake8 and Dockerfile hadolint checkers.

## 0.7.1 (2020-11-10)

* Adds support for specifying `htcondor_max_runtime` and `htcondor_accounting_group` for HTCondor compute backend jobs.
* Fixes Docker build by properly exiting when there are problems with `myschedd` installation.

## 0.7.0 (2020-10-20)

* Adds support for running unpacked Docker images from CVMFS on HTCondor jobs.
* Adds support for pulling private images using image pull secrets.
* Adds support for VOMS proxy as a new authentication method.
* Adds pinning of all Python dependencies allowing to easily rebuild component images at later times.
* Fixes HTCondor job submission retry technique.
* Changes error reporting on Docker image related failures.
* Changes runtime pods to prefix user workflows with the configured REANA prefix.
* Changes CVMFS to be read-only mount.
* Changes runtime job instantiation into the configured runtime namespace.
* Changes test suite to enable running tests locally also on macOS platform.
* Changes CERN HTCondor compute backend to use the new `myschedd` connection library.
* Changes CERN Slurm compute backend to improve job status detection.
* Changes base image to use Python 3.8.
* Changes code formatting to respect `black` coding style.
* Changes documentation to single-page layout.

## 0.6.1 (2020-05-25)

* Upgrades REANA-Commons package using latest Kubernetes Python client version.

## 0.6.0 (2019-12-20)

* Adds generic job manager class and provides example classes for CERN HTCondor
  and CERN Slurm clusters.
* Moves job controller to the same Kubernetes pod with the
  REANA-Workflow-Engine-\* (sidecar pattern).
* Adds sidecar container to the Kubernetes job pod if Kerberos authentication
  is required.
* Provides user secrets to the job container runtime tasks.
* Refactors job monitoring using singleton pattern.

## 0.5.1 (2019-04-23)

* Pins `urllib3` due to a conflict while installing `Kubernetes` Python
  library.
* Fixes documenation build badge.

## 0.5.0 (2019-04-23)

* Adds a new endpoint to delete jobs (Kubernetes).
* Introduces new common interface for job management which defines what the
  compute backends should offer to be compatible with REANA, currently only
  Kubernetes backend is supported.
* Fixes security vulnerability which allowed users to access other people's
  workspaces.
* Makes CVMFS mounts optional and configurable at repository level.
* Updates the creation of CVMFS volumes specification, it now uses normal
  persistent volume claims.
* Increases stability and improves test coverage.

## 0.4.0 (2018-11-06)

* Improves REST API documentation rendering.
* Changes license to MIT.

## 0.3.2 (2018-09-26)

* Adapts Kubernetes API adaptor to mount shared volumes on jobs as CEPH
  `persistentVolumeClaim`'s (managed by `reana-cluster`) instead of plain
  CEPH volumes.

## 0.3.1 (2018-09-07)

* Pins REANA-Commons and REANA-DB dependencies.

## 0.3.0 (2018-08-10)

* Adds uwsgi for production deployments.
* Switches from pykube to official Kubernetes python client.
* Adds compatibility with latest Kubernetes.

## 0.2.0 (2018-04-19)

* Adds dockerignore file to ease developments.

## 0.1.0 (2018-01-30)

* Initial public release.
