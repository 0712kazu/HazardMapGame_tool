open(IN,"hzd_id.dat") || die "Can't open hzd_id.dat\n";
open(HZD_P20,"hzd_p20.csv") || die "Can't open hzd_p20.csv\n";
open(HZD_G04P,"hzd_g04p.csv") || die "Can't open hzd_g04p.csv\n";
open(HZD_B01P,"hzd_b01p.csv") || die "Can't open hzd_b01p.csv\n";
open(HZD_A30,"hzd_a30.csv") || die "Can't open hzd_a30.csv\n";
open(HZD_A31P,"hzd_a31p.csv") || die "Can't open hzd_a31p.csv\n";
open(HZD_A33,"hzd_a33.csv") || die "Can't open hzd_a33.csv\n";
open(HZD_A40,"hzd_a40.csv") || die "Can't open hzd_a40.csv\n";
open(HZD_A46,"hzd_a46.csv") || die "Can't open hzd_a46.csv\n";
open(HZD_A48,"hzd_a48.csv") || die "Can't open hzd_a48.csv\n";
open(HZD_A49,"hzd_a49.csv") || die "Can't open hzd_a49.csv\n";
open(OUT,">hzd_join.csv") || die "Can't open hzd_join.csv\n";
open(OUTCK,">hzd_join_ck.csv") || die "Can't open hzd_join_ck.csv\n";
open(OUTCK2,">hzd_join_ck2.csv") || die "Can't open hzd_join_ck2.csv\n";
while(<IN>){
	s/\s+$//;
	$all_id{$_}=1;
}
close(IN);

while(<HZD_P20>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$p20{$fld[0]}=$fld[1];
}
close(HZD_P20);

while(<HZD_G04P>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$g04p_lank{$fld[0]}=$fld[1];
}
close(HZD_G04P);

while(<HZD_B01P>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$b01p_lank{$fld[0]}=$fld[1];
}
close(HZD_B01P);

while(<HZD_A30>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$a30_lank{$fld[0]}=$fld[1];
}
close(HZD_A30);

while(<HZD_A31P>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$a31p_lank{$fld[0]}=$fld[1];
}
close(HZD_B01P);

while(<HZD_A33>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$a33_lank{$fld[0]}=$fld[1];
}
close(HZD_A33);

while(<HZD_A40>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$a40_lank{$fld[0]}=$fld[1];
}
close(HZD_A40);

while(<HZD_A46>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$a46_lank{$fld[0]}=$fld[1];
}
close(HZD_A46);

while(<HZD_A48>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$a48_lank{$fld[0]}=$fld[1];
}
close(HZD_A48);

while(<HZD_A49>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$a49_lank{$fld[0]}=$fld[1];
}
close(HZD_A49);

$w_p20 =1;
$w_g04p=1;
$w_b01p=1;
$w_a30 =1;
$w_a31p=1;
$w_a33 =1;
$w_a40 =0.2;
$w_a46 =1;
$w_a48 =1;
$w_a49 =1;
 print OUTCK2 "id,P20避難所数,SUM危険度合計,G04傾斜度,B01確率論的地震動予測,A30竜巻,A31洪水浸水想定区域,A33土砂災害警戒区域,A40津波浸水想定区域,A46地ずべり防止区域,A48災害危険区域,A49高潮浸水想定区域\n";
foreach $key (sort{$a<=>$b}(keys(%all_id))){
	$hinan=int((($p20{$key}+0)*$w_p20)+0.5);
	$hzd_g04p=($g04p_lank{$key}+0)*$w_g04p;
	$hzd_b01p=($b01p_lank{$key}+0)*$w_b01p;
	$hzd_a30=($a30_lank{$key}+0)*$w_a30;
	$hzd_a31p=($a31p_lank{$key}+0)*$w_a31p;
	$hzd_a33=($a33_lank{$key}+0)*$w_a33;
	$hzd_a40=($a40_lank{$key}+0)*$w_a40;
	$hzd_a46=($a46_lank{$key}+0)*$w_a46;
	$hzd_a48=($a48_lank{$key}+0)*$w_a48;
	$hzd_a49=($a49_lank{$key}+0)*$w_a49;
	$hzd=int($hzd_g04p+$hzd_b01p+$hzd_a30+$hzd_a31p+$hzd_a33+$hzd_a40+$hzd_a46+$hzd_a48+$hzd_a49+0.5);
	$hzd1=int($hzd_g04p+$hzd_b01p+0.5);
	$hzd2=int($hzd_a30+$hzd_a31p+$hzd_a33+$hzd_a40+$hzd_a46+$hzd_a48+$hzd_a49+0.5);
	$line=sprintf("%s,%s,%s,%s",$key,$hinan,$hzd1,$hzd2);
	$lineck=sprintf("%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s",$key,$hinan,$hzd,$hzd_g04p,$hzd_b01p,$hzd_a30,$hzd_a31p,$hzd_a33,$hzd_a40,$hzd_a46,$hzd_a48,$hzd_a49);
	print OUT "$line\n";
	print OUTCK "$lineck\n";
	print OUTCK2 "$lineck\n";
}
close(OUT);
