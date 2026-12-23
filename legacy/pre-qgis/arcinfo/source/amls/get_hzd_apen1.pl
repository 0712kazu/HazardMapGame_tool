open(IN,"tmp.dat") || die "Can't open tmp.dat\n";
open(OUT,">tmp.aml") || die "Can't open tmp.aml\n";
$hzd_v=$ARGV[0];
$lay=$ARGV[1];
$ftype=$ARGV[2];
$dir=substr($lay,0,3);
while(<IN>){
	s/\s+$//;
	$mesh{$_}=1;
}

print OUT "&s ck = 0\n";
foreach $key (sort(keys(%mesh))){
	$line=sprintf("&if [ exists ../%s/%s/m1_dir/%s_%s -cov ] &then &s ck = 1",$hzd_v,$dir,$lay,$key);
	print OUT "$line\n";
}
print OUT "&if %ck% = 1 &then &do\n";
print OUT "append tmp $ftype all\n";
foreach $key (sort(keys(%mesh))){
	$line=sprintf("&if [ exists ../%s/%s/m1_dir/%s_%s -cov ] &then ../%s/%s/m1_dir/%s_%s",$hzd_v,$dir,$lay,$key,$hzd_v,$dir,$lay,$key);
	print OUT "$line\n";
}
print OUT "end\n";
if($ftype eq 'point'){
	print OUT "build tmp point\n";
}
if($ftype eq 'line'){
	print OUT "build tmp line\n";
}
if($ftype eq 'poly'){
	print OUT "clean tmp # 0 0.0000001\n";
}
print OUT "&end\n";
print OUT "&if ^ [ exists tmp -cov ] &then &do\n";
print OUT "create tmp\n";
print OUT "build tmp\n";
print OUT "additem tmp.pat tmp.pat a49_003 40 40 c\n";
print OUT "additem tmp.pat tmp.pat value 5 5 n 1\n";
print OUT "&end\n";
print OUT "&return\n";
